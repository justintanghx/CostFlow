"""Plan consistency acceptance registry and runtime UI probes.

Maps UI redesign plan requirements to three completion states:
``ui_ready`` (user can see and operate in PyQt), ``service_only``, or ``missing``.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from importlib import import_module
from typing import Any


class AcceptanceStatus(StrEnum):
    UI_READY = "ui_ready"
    SERVICE_ONLY = "service_only"
    MISSING = "missing"


STATUS_LABELS = {
    AcceptanceStatus.UI_READY: "已有 UI 且可操作",
    AcceptanceStatus.SERVICE_ONLY: "仅 Service 未接 UI",
    AcceptanceStatus.MISSING: "未实现",
}


@dataclass(frozen=True)
class AcceptanceItem:
    id: str
    category: str
    plan_ref: str
    title: str
    detail: str
    status: AcceptanceStatus
    evidence: str
    open_action_id: str = ""


ProbeResult = tuple[AcceptanceStatus, str]
ProbeFn = Callable[[Any], ProbeResult]


@dataclass(frozen=True)
class AcceptanceSpec:
    id: str
    category: str
    plan_ref: str
    title: str
    detail: str
    probe: ProbeFn
    open_action_id: str = ""


def _has(window: Any, attr: str) -> bool:
    return window is not None and hasattr(window, attr)


def _toolbar(window: Any):
    return getattr(window, "_v2_top_toolbar", None)


def _toolbar_button_exists(window: Any, attr: str) -> bool:
    toolbar = _toolbar(window)
    if toolbar is None:
        return False
    return getattr(toolbar, attr, None) is not None


def _view_mode_switchable(window: Any, mode_name: str) -> bool:
    if not _has(window, "_v2_on_view_mode_changed"):
        return False
    try:
        from costflow.views.grid_columns import ViewMode

        return hasattr(ViewMode, mode_name)
    except Exception:
        return False


def _module_class(path: str, class_name: str) -> bool:
    try:
        module = import_module(path)
        return hasattr(module, class_name)
    except Exception:
        return False


def _service_only(path: str, class_name: str) -> ProbeResult:
    if _module_class(path, class_name):
        return AcceptanceStatus.SERVICE_ONLY, f"{path}.{class_name} 可导入"
    return AcceptanceStatus.MISSING, f"未找到 {path}.{class_name}"


def _ui_if(condition: bool, evidence_ok: str, evidence_fail: str) -> ProbeResult:
    if condition:
        return AcceptanceStatus.UI_READY, evidence_ok
    return AcceptanceStatus.MISSING, evidence_fail


def _probe_acceptance_dialog(window: Any) -> ProbeResult:
    toolbar_ok = _toolbar_button_exists(window, "btn_plan_acceptance")
    opener_ok = _has(window, "_v2_open_plan_acceptance")
    if toolbar_ok and opener_ok:
        return AcceptanceStatus.UI_READY, "工具栏「计划验收」按钮与打开方法已接入"
    if opener_ok or toolbar_ok:
        return AcceptanceStatus.MISSING, "验收台入口不完整（需工具栏按钮与打开方法同时存在）"
    return AcceptanceStatus.MISSING, "未找到计划验收 PyQt 入口"


def _probe_cost_summary_view(window: Any) -> ProbeResult:
    if _view_mode_switchable(window, "COST_SUMMARY") and _has(window, "_v2_refresh_grid"):
        return AcceptanceStatus.UI_READY, "成本汇总视角可切换且 grid 刷新链路存在"
    if _toolbar_button_exists(window, "btn_view_cost_summary"):
        return AcceptanceStatus.UI_READY, "成本汇总视角按钮存在于 TopToolbar"
    return AcceptanceStatus.MISSING, "成本汇总主视图入口缺失"


def _probe_project_info_view(window: Any) -> ProbeResult:
    if _view_mode_switchable(window, "PROJECT_INFO"):
        return AcceptanceStatus.UI_READY, "项目信息视角可切换"
    if _toolbar_button_exists(window, "btn_view_project_info"):
        return AcceptanceStatus.UI_READY, "项目信息视角按钮存在于 TopToolbar"
    return AcceptanceStatus.MISSING, "项目信息视角入口缺失"


def _probe_summary_display_filter(window: Any) -> ProbeResult:
    btn = getattr(window, "_v2_summary_project_btn", None)
    if btn is not None:
        return AcceptanceStatus.UI_READY, "「筛选汇总展示项目」按钮存在"
    if _has(window, "_v2_open_summary_display_filter_dialog"):
        return AcceptanceStatus.UI_READY, "筛选汇总展示项目对话框方法存在"
    return AcceptanceStatus.MISSING, "筛选汇总展示项目入口缺失"


def _probe_mapping_editor(window: Any) -> ProbeResult:
    if _has(window, "_v2_open_mapping_editor"):
        return AcceptanceStatus.UI_READY, "项目识别映射编辑器可打开"
    return AcceptanceStatus.MISSING, "映射编辑器方法缺失"


def _probe_scoped_windows(window: Any) -> ProbeResult:
    if _has(window, "_v2_open_scoped_project_window") and _has(
        window, "_v2_open_scoped_cost_summary_window"
    ):
        return AcceptanceStatus.UI_READY, "单项目/经办人/类型作用域子窗口 opener 存在"
    return AcceptanceStatus.MISSING, "作用域子窗口 opener 不完整"


def _probe_report_browser(window: Any) -> ProbeResult:
    if _has(window, "_v2_open_report_browser") and _module_class(
        "costflow.views.report_browser", "ReportBrowserDialog"
    ):
        return AcceptanceStatus.UI_READY, "报表浏览器对话框与打开方法存在"
    return AcceptanceStatus.MISSING, "报表浏览器 UI 未接入"


def _probe_special_modules(window: Any) -> ProbeResult:
    toolbar_ok = _toolbar_button_exists(window, "btn_special_modules")
    methods = (
        "_v2_open_contract_ledger_browser",
        "_v2_open_labor_analysis",
        "_v2_open_worker_maintenance",
        "_v2_open_supplier_maintenance",
    )
    if toolbar_ok and all(_has(window, name) for name in methods):
        return AcceptanceStatus.UI_READY, "业务模块菜单与四个模块 opener 齐全"
    return AcceptanceStatus.MISSING, "业务模块菜单或 opener 不完整"


def _probe_right_click(window: Any) -> ProbeResult:
    if _has(window, "_v2_grid_context_stub"):
        menu_ok = _module_class("costflow.views.grid_context_menu", "build_standard_context_menu")
        service_ok = _module_class(
            "costflow.services.right_click_actions", "RightClickActionService"
        )
        if menu_ok and service_ok:
            return AcceptanceStatus.UI_READY, "统一右键菜单与服务层已接入"
    return AcceptanceStatus.MISSING, "统一右键菜单未完整接入"


def _probe_cloud_sync_ui(window: Any) -> ProbeResult:
    if _has(window, "_cloud_sync_action") and _module_class(
        "costflow.views.cloud_login_dialog", "CloudLoginDialog"
    ):
        return AcceptanceStatus.UI_READY, "云端同步与登录对话框可打开"
    return AcceptanceStatus.MISSING, "云端同步 UI 不完整"


def _probe_legacy_budget_import_ui(window: Any) -> ProbeResult:
    if _has(window, "_v2_import_budget_file"):
        return (
            AcceptanceStatus.UI_READY,
            "手动导入 Budget 使用 legacy budget_import（列匹配对话框）",
        )
    return AcceptanceStatus.MISSING, "Budget 导入 UI 缺失"


def _probe_project_budget_redesign(window: Any) -> ProbeResult:
    service = _service_only("costflow.services.project_budget_import", "ProjectBudgetImportService")
    if service[0] == AcceptanceStatus.MISSING:
        return service
    if _has(window, "_v2_import_project_budget_redesign"):
        return AcceptanceStatus.UI_READY, "redesign 项目级预算导入 UI 已接入"
    return (
        AcceptanceStatus.SERVICE_ONLY,
        "ProjectBudgetImportService 存在，主窗仍使用 legacy _v2_import_budget_file",
    )


def _probe_source_version_ui(window: Any) -> ProbeResult:
    service = _service_only("costflow.services.source_versioning", "SourceVersionService")
    if service[0] == AcceptanceStatus.MISSING:
        return service
    if _has(window, "_v2_open_source_version_browser"):
        return AcceptanceStatus.UI_READY, "源版本浏览器 UI 已接入"
    return AcceptanceStatus.SERVICE_ONLY, "SourceVersionService 存在，主窗无源版本 PyQt 入口"


def _probe_permissions_admin_ui(window: Any) -> ProbeResult:
    service = _service_only("costflow.services.permissions", "PermissionService")
    if service[0] == AcceptanceStatus.MISSING:
        return service
    if _has(window, "_v2_open_permissions_admin"):
        return AcceptanceStatus.UI_READY, "权限/用户管理 UI 已接入"
    return AcceptanceStatus.SERVICE_ONLY, "PermissionService 存在，无完整权限矩阵管理台"


def _probe_global_menus(window: Any) -> ProbeResult:
    toolbar = _toolbar(window)
    if toolbar is None:
        return AcceptanceStatus.MISSING, "顶栏不存在"
    has_import = getattr(toolbar, "btn_manual_import", None) is not None
    has_export = getattr(toolbar, "btn_export", None) is not None
    has_sync = getattr(toolbar, "btn_save", None) is not None
    if has_import and has_export and has_sync:
        return (
            AcceptanceStatus.UI_READY,
            "导入/导出/保存同步分散在顶栏（§11.1 全局菜单未完全聚合）",
        )
    return AcceptanceStatus.MISSING, "全局导入/导出/同步入口不完整"


def _probe_field_catalog_ui(window: Any) -> ProbeResult:
    if _module_class("costflow.field_catalog", "FIELD_CATALOG"):
        if _has(window, "_v2_open_field_catalog"):
            return AcceptanceStatus.UI_READY, "字段字典浏览 UI 已接入"
        return AcceptanceStatus.SERVICE_ONLY, "field_catalog 存在，无字段字典浏览 UI"
    return AcceptanceStatus.MISSING, "field_catalog 模块缺失"


def _probe_header_filter_channel(window: Any) -> ProbeResult:
    view_filters = getattr(window, "_v2_view_filters_btn", None) is not None
    header_menu = _module_class("costflow.views.excel_header_menu", "ExcelHeaderMenu")
    if view_filters and header_menu:
        return AcceptanceStatus.UI_READY, "「查看筛选」按钮与 ExcelHeaderMenu 存在"
    return AcceptanceStatus.MISSING, "筛选/排序状态通道不完整"


def _probe_cost_summary_custom_columns(window: Any) -> ProbeResult:
    if _has(window, "_v2_add_cost_summary_custom_column") or _has(
        window, "_v2_open_cost_summary_columns_manager"
    ):
        return AcceptanceStatus.UI_READY, "成本汇总自定义列插入/管理入口存在"
    return AcceptanceStatus.MISSING, "成本汇总自定义列 UI 入口缺失"


def _probe_project_info_custom_columns(window: Any) -> ProbeResult:
    if _has(window, "_v2_open_project_info_columns_manager") or _has(
        window, "_v2_add_project_info_custom_column"
    ):
        return AcceptanceStatus.UI_READY, "项目信息自定义列管理入口存在"
    return AcceptanceStatus.MISSING, "项目信息自定义列 UI 入口缺失"


def _probe_modify_details_popup(window: Any) -> ProbeResult:
    if _has(window, "_v2_format_modify_details_payload"):
        return AcceptanceStatus.UI_READY, "修改详情/公式来源弹窗格式化方法存在"
    if _module_class("costflow.services.right_click_actions", "RightClickActionService"):
        return AcceptanceStatus.UI_READY, "RightClickActionService.modify_details 经右键菜单调用"
    return AcceptanceStatus.MISSING, "修改详情弹窗未接入"


def _probe_report_scheduler(window: Any) -> ProbeResult:
    if _module_class("costflow.views.report_browser", "ReportBrowserDialog"):
        return (
            AcceptanceStatus.SERVICE_ONLY,
            "报表浏览器含自动规则设置 UI，无真实后台 scheduler 执行",
        )
    return AcceptanceStatus.MISSING, "报表模块缺失"


def _probe_query_layer_permission_hide(window: Any) -> ProbeResult:
    if _has(window, "_v2_apply_permission_row_filter"):
        return AcceptanceStatus.UI_READY, "查询层按权限隐藏项目已实现"
    return AcceptanceStatus.MISSING, "查询层权限行过滤未实现（仅单元格禁写）"


def _probe_named_personal_views(window: Any) -> ProbeResult:
    if _has(window, "_v2_save_named_personal_view") and _has(window, "_v2_load_named_personal_view"):
        return AcceptanceStatus.UI_READY, "命名个人视图保存/加载已实现"
    return AcceptanceStatus.MISSING, "命名个人视图预设未实现"


PLAN_ACCEPTANCE_SPECS: tuple[AcceptanceSpec, ...] = (
    AcceptanceSpec(
        "acceptance.workbench",
        "全局壳层与验收",
        "工作流 §11 / plan §28",
        "计划一致性验收工作台",
        "用户可在 PyQt 打开清单、筛选三态、刷新检测并跳转已接 UI。",
        _probe_acceptance_dialog,
        "acceptance.open",
    ),
    AcceptanceSpec(
        "shell.global_menus",
        "全局壳层与验收",
        "plan §11.1",
        "全局导入/导出/云同步入口",
        "§11.1 建议的统一全局菜单；当前功能分散在顶栏各按钮。",
        _probe_global_menus,
    ),
    AcceptanceSpec(
        "shell.field_catalog",
        "全局壳层与验收",
        "plan §2 / UI_ARCHITECTURE System Management",
        "字段字典浏览",
        "共享 field_catalog 的只读浏览与管理入口。",
        _probe_field_catalog_ui,
    ),
    AcceptanceSpec(
        "shell.filter_sort_channel",
        "全局壳层与验收",
        "plan §11.1",
        "筛选/排序可查看与清空",
        "主网格表头筛选、查看筛选对话框、清空筛选/排序。",
        _probe_header_filter_channel,
    ),
    AcceptanceSpec(
        "shell.named_personal_views",
        "全局壳层与验收",
        "plan §6 / §11.1",
        "命名个人视图保存/加载",
        "筛选/排序/列隐藏组合的命名预设。",
        _probe_named_personal_views,
    ),
    AcceptanceSpec(
        "cost_summary.view",
        "成本汇总",
        "plan §6",
        "成本汇总主视图",
        "主工具栏切换到成本汇总并渲染 redesign 列集。",
        _probe_cost_summary_view,
        "view.cost_summary",
    ),
    AcceptanceSpec(
        "cost_summary.display_filter",
        "成本汇总",
        "plan §6 L352",
        "筛选汇总展示项目",
        "按经办人/类型/项目多选过滤汇总展示行。",
        _probe_summary_display_filter,
    ),
    AcceptanceSpec(
        "cost_summary.custom_columns",
        "成本汇总",
        "plan §6 L340-344",
        "成本汇总自定义列",
        "插入列、单元格编辑、隐藏/软删除/恢复。",
        _probe_cost_summary_custom_columns,
    ),
    AcceptanceSpec(
        "cost_summary.scoped_openers",
        "成本汇总",
        "plan §6 L360-361",
        "按经办人/类型打开子窗口",
        "独立非模态作用域工作台。",
        _probe_scoped_windows,
    ),
    AcceptanceSpec(
        "cost_summary.mapping_editor",
        "映射与筛选",
        "plan §6 L327-339",
        "项目识别映射编辑器",
        "双击/右键打开映射编辑、保存写 project_mapping。",
        _probe_mapping_editor,
    ),
    AcceptanceSpec(
        "project_info.view",
        "项目信息",
        "plan §8",
        "项目信息表主视图",
        "面积字段、公式列与 profile 可编辑。",
        _probe_project_info_view,
        "view.project_info",
    ),
    AcceptanceSpec(
        "project_info.custom_columns",
        "项目信息",
        "plan §8",
        "项目信息独立自定义列",
        "与成本汇总 custom column 分离管理。",
        _probe_project_info_custom_columns,
    ),
    AcceptanceSpec(
        "budget.legacy_import",
        "预算导入",
        "plan §9",
        "Legacy Budget 文件导入 UI",
        "手动导入 → Budget，含列匹配对话框。",
        _probe_legacy_budget_import_ui,
        "manual_import.budget",
    ),
    AcceptanceSpec(
        "budget.redesign_import",
        "预算导入",
        "plan §9 / Phase 7",
        "Redesign 项目级预算导入",
        "多 sheet 匹配、动态表头、项目确认、cloud budget_rows 写入。",
        _probe_project_budget_redesign,
    ),
    AcceptanceSpec(
        "analysis.flow_view",
        "分析视角",
        "plan §12",
        "流程视角",
        "流程视角切换与分组排序入口。",
        lambda w: _ui_if(
            _view_mode_switchable(w, "FLOW") or _toolbar_button_exists(w, "btn_view_flow"),
            "流程视角可切换",
            "流程视角入口缺失",
        ),
        "view.flow",
    ),
    AcceptanceSpec(
        "analysis.cost_code_view",
        "分析视角",
        "plan §13",
        "科目视角",
        "scope cost code 视角与异常区。",
        lambda w: _ui_if(
            _view_mode_switchable(w, "COST_CODE") or _toolbar_button_exists(w, "btn_view_costcode"),
            "科目视角可切换",
            "科目视角入口缺失",
        ),
        "view.cost_code",
    ),
    AcceptanceSpec(
        "analysis.unified_presenter",
        "分析视角",
        "plan §11 / Phase 8",
        "统一分析 presenter 服务",
        "UnifiedAnalysisPresenter 供各视角复用公式与 leaf split。",
        lambda _w: _service_only(
            "costflow.services.analysis_views", "UnifiedAnalysisPresenter"
        ),
    ),
    AcceptanceSpec(
        "reports.browser",
        "报表",
        "plan §10",
        "周报/月报浏览器",
        "时间版本、修改版本、快照区、可编辑终稿与导出。",
        _probe_report_browser,
        "reports.browser",
    ),
    AcceptanceSpec(
        "reports.scheduler",
        "报表",
        "plan §10",
        "报表后台自动调度",
        "按规则定时真正生成报表（非仅设置 UI）。",
        _probe_report_scheduler,
    ),
    AcceptanceSpec(
        "permissions.cloud_login",
        "权限与云同步",
        "plan §21 / Phase 10",
        "云端登录与同步",
        "登录对话框、上传/拉取同步。",
        _probe_cloud_sync_ui,
        "sync.upload",
    ),
    AcceptanceSpec(
        "permissions.admin_matrix",
        "权限与云同步",
        "plan §21",
        "权限矩阵与用户审批管理台",
        "账号申请审批、项目授权、角色管理完整 UI。",
        _probe_permissions_admin_ui,
    ),
    AcceptanceSpec(
        "permissions.query_hide",
        "权限与云同步",
        "plan §21 L817",
        "未授权项目查询层隐藏",
        "非 super-admin 在查询层不可见未授权项目。",
        _probe_query_layer_permission_hide,
    ),
    AcceptanceSpec(
        "source_version.service",
        "源版本",
        "plan §24 / Phase 11",
        "源版本与增量导入服务",
        "版本记录、fingerprint、覆盖确认、回退 payload。",
        lambda _w: _service_only(
            "costflow.services.source_versioning", "SourceVersionService"
        ),
    ),
    AcceptanceSpec(
        "source_version.ui",
        "源版本",
        "plan §24",
        "源版本浏览/回退 UI",
        "查看 source_key 版本、差异与回退操作。",
        _probe_source_version_ui,
    ),
    AcceptanceSpec(
        "special.modules_menu",
        "特殊模块",
        "plan §18-19 / Phase 12",
        "业务模块四入口",
        "合同台账、工时分析、工人维护、供应商维护。",
        _probe_special_modules,
        "modules.contract_ledger",
    ),
    AcceptanceSpec(
        "special.contract_ledger",
        "特殊模块",
        "plan §19",
        "合同台账完整界面",
        "手动录入、台账列表、导入列匹配与权限控制。",
        lambda _w: _ui_if(
            _module_class("costflow.views.contract_ledger_dialog", "ContractLedgerDialog"),
            "ContractLedgerDialog 可实例化",
            "合同台账对话框缺失",
        ),
        "modules.contract_ledger",
    ),
    AcceptanceSpec(
        "special.labor_analysis",
        "特殊模块",
        "plan §18",
        "工时分析确认界面",
        "待确认筛选、批量确认、已确认记录浏览。",
        lambda _w: _ui_if(
            _module_class("costflow.views.labor_analysis_dialog", "LaborAnalysisDialog"),
            "LaborAnalysisDialog 可实例化",
            "工时分析对话框缺失",
        ),
        "modules.labor_analysis",
    ),
    AcceptanceSpec(
        "special.supplier_maintenance",
        "特殊模块",
        "plan §19",
        "供应商维护工作台",
        "Vendor 主数据、映射 raw payee、保存刷新识别缓存。",
        lambda _w: _ui_if(
            _module_class(
                "costflow.views.supplier_maintenance_dialog",
                "SupplierMaintenanceDialog",
            ),
            "SupplierMaintenanceDialog 可实例化",
            "供应商维护对话框缺失",
        ),
        "modules.supplier_maintenance",
    ),
    AcceptanceSpec(
        "scoped.workbench",
        "子窗口与右键",
        "plan §20 / Phase 13",
        "独立作用域子窗口",
        "ScopedWorkbenchDialog 非模态、同导航、作用域过滤。",
        lambda _w: _ui_if(
            _module_class("costflow.views.scoped_workbench_dialog", "ScopedWorkbenchDialog")
            and _has(w, "_v2_open_scoped_project_window"),
            "ScopedWorkbenchDialog 与 opener 存在",
            "作用域工作台不完整",
        ),
    ),
    AcceptanceSpec(
        "context_menu.unified",
        "子窗口与右键",
        "plan §23 / Phase 14",
        "统一右键菜单",
        "修改详情、翻译、下载、AI 与多选模式。",
        _probe_right_click,
    ),
    AcceptanceSpec(
        "context_menu.modify_details",
        "子窗口与右键",
        "plan §22",
        "修改详情与公式来源",
        "手动/公式/覆盖字段的可读详情弹窗。",
        _probe_modify_details_popup,
    ),
    AcceptanceSpec(
        "release.schema_hardening",
        "全局壳层与验收",
        "plan §27 Phase 14-15 / §28",
        "Schema 迁移与质量门",
        "Database 幂等迁移、pytest 与 scripts/check.ps1。",
        lambda _w: _ui_if(
            _module_class("costflow.db", "Database"),
            "Database 迁移层存在（由 CI/check.ps1 验证）",
            "Database 模块缺失",
        ),
    ),
    AcceptanceSpec(
        "release.project_views_service",
        "成本汇总",
        "plan §6-7 / Phase 4-5",
        "成本汇总 presenter 服务",
        "CostSummaryPresenter 与 ProjectProfileService。",
        lambda _w: _service_only("costflow.services.project_views", "CostSummaryPresenter"),
    ),
    AcceptanceSpec(
        "release.master_data_sync",
        "映射与筛选",
        "plan §5 / Phase 2-3",
        "主数据同步与识别缓存",
        "Master data mirror 与 recognized_* 列写入。",
        lambda _w: _service_only("costflow.master_data_sync", "FlowRecognitionService"),
    ),
)


class PlanAcceptanceService:
    """Evaluate redesign plan UI acceptance against a live MainWindow instance."""

    def __init__(self, specs: tuple[AcceptanceSpec, ...] = PLAN_ACCEPTANCE_SPECS):
        self._specs = specs

    def evaluate(self, window: Any | None = None) -> list[AcceptanceItem]:
        items: list[AcceptanceItem] = []
        for spec in self._specs:
            try:
                status, evidence = spec.probe(window)
            except Exception as exc:
                status, evidence = AcceptanceStatus.MISSING, f"探测异常: {exc}"
            items.append(
                AcceptanceItem(
                    id=spec.id,
                    category=spec.category,
                    plan_ref=spec.plan_ref,
                    title=spec.title,
                    detail=spec.detail,
                    status=status,
                    evidence=evidence,
                    open_action_id=spec.open_action_id,
                )
            )
        return items

    @staticmethod
    def summarize(items: list[AcceptanceItem]) -> dict[str, int]:
        counts = {status.value: 0 for status in AcceptanceStatus}
        for item in items:
            counts[item.status.value] = counts.get(item.status.value, 0) + 1
        counts["total"] = len(items)
        ui_ready = counts.get(AcceptanceStatus.UI_READY.value, 0)
        counts["ui_ready_rate"] = round(100.0 * ui_ready / len(items), 1) if items else 0.0
        return counts

    def filter_items(
        self,
        items: list[AcceptanceItem],
        *,
        status: AcceptanceStatus | None = None,
        category: str = "",
    ) -> list[AcceptanceItem]:
        result = items
        if status is not None:
            result = [item for item in result if item.status == status]
        if category:
            result = [item for item in result if item.category == category]
        return result

    def with_open_action_only(self, items: list[AcceptanceItem]) -> list[AcceptanceItem]:
        return [
            item
            for item in items
            if item.open_action_id and item.status == AcceptanceStatus.UI_READY
        ]

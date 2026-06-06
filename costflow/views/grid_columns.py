"""Column definitions for the dynamic-cost grid (item 8 + 项目 6 + 项目 8).

Each ``GridColumn`` is one leaf column in the grid; columns are grouped
into ``GridGroup`` bands. The header view draws the bands as two extra
rows above the leaf-column labels. ``visible_modes`` controls whether a
column shows up in the 科目视角 / 合约视角 / 流程视角 — matching the
user spec.

项目 8 — 合约视角列重排：
    合约规划栏 → 合同栏 → 动态成本(单列) → 付款信息栏 → 付款比例栏
    → 剩余未付款栏 → 下载信息栏

项目 6 — 表头浅色商务配色：每个 group 用浅色背景 + 深色字体，避免
之前满底深色色块挡字的问题；旧的 G_DYNAMIC 嵌套被打散为并列顶级
组，否则无法实现「合同栏 → 动态成本Cost Code → 付款信息栏」的并排
顺序。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Callable, Iterable, List, Optional, Sequence, Set, Tuple

from costflow.field_catalog import standard_field_key_for_grid_key


class ViewMode(str, Enum):
    COST_SUMMARY = "cost_summary"  # 跨项目成本汇总视角
    PROJECT_INFO = "project_info"  # 项目信息表
    COST_CODE = "cost_code"   # 动态成本科目视角
    CONTRACT = "contract"     # 动态成本合约视角
    FLOW = "flow"             # 流程视角 (Phase 2.1) — flat single-group columns
    SUPPLIER = "supplier"     # 供应商视角
    METRICS = "metrics"       # 指标分析视角
    FEE_CATEGORY = "fee_category"  # 人工/材料/分包商/其他费用视角


# Group ids
G_COST_CODE = "cost_code_band"      # 科目代码栏  (cost_code view only)
G_BUDGET = "budget_band"            # 预算栏       (cost_code view only)
G_SUBJECT_DYNAMIC = "subject_dynamic_band"  # 动态成本汇总栏 (cost_code view only)
G_PLAN = "plan_band"                # 合约规划栏   (项目 8 — 新)
G_CONTRACT = "contract_band"        # 合同栏
G_DYN_CODE = "dyn_code_band"        # 动态成本     (项目 8 — 新单列组)
G_PAYMENT = "payment_band"          # 付款信息栏
G_PAY_RATIO = "pay_ratio_band"      # 付款比例栏
G_REMAIN = "remain_band"            # 剩余未付款栏
G_DOWNLOAD = "download_band"        # 下载信息栏
G_ANALYSIS = "analysis_band"        # 供应商 / 指标分析栏
G_SUPPLIER = "supplier_analysis_band"  # 供应商项目横向栏
G_FEE = "fee_band"                  # 费用类别栏
G_FEE_BUDGET = "fee_budget_band"    # 费用类别预算栏
G_FEE_CONTRACT = "fee_contract_band"  # 费用类别合同栏
G_FEE_DYNAMIC = "fee_dynamic_band"  # 费用类别动态成本栏
G_SUMMARY_PROJECT = "summary_project_band"
G_SUMMARY_COST = "summary_cost_band"
G_SUMMARY_PAYMENT = "summary_payment_band"
G_SUMMARY_STATUS = "summary_status_band"
G_PROJECT_INFO_BASE = "project_info_base_band"
G_PROJECT_INFO_MAIN = "project_info_main_band"
G_PROJECT_INFO_ADU = "project_info_adu_band"
G_PROJECT_INFO_FORMULA = "project_info_formula_band"

# 兼容旧导入（部分 presenter 代码仍引用）。新代码全部走上面的 G_* 常量。
G_DYNAMIC = G_DYN_CODE


@dataclass
class GridGroup:
    group_id: str
    label: str
    visible_modes: Set[ViewMode] = field(default_factory=lambda: {ViewMode.COST_CODE, ViewMode.CONTRACT})
    parent_group: Optional[str] = None   # for nested headers (no longer used after 项目 8)
    # 项目 6 — 浅色商务配色：浅底 + 深字。
    bg: str = "#DCE7F7"
    fg: str = "#1A3A6C"


@dataclass
class GridColumn:
    key: str                         # internal column key
    label: str                       # visible header
    group_id: str
    editable: bool = False
    width: int = 120
    align: str = "left"              # left / right / center
    visible_modes: Set[ViewMode] = field(default_factory=lambda: {ViewMode.COST_CODE, ViewMode.CONTRACT})
    dropdown: Optional[str] = None   # dropdown key — resolved by the dropdown provider
    multi_select: bool = False
    is_amount: bool = False
    is_percent: bool = False
    description: str = ""
    field_key: Optional[str] = None

    def visible_in(self, mode: ViewMode) -> bool:
        return mode in self.visible_modes

    def __post_init__(self) -> None:
        if self.field_key is None:
            self.field_key = standard_field_key_for_grid_key(self.key)


# ---------------------------------------------------------------------------
# Group + column registry — 项目 8 列结构
# ---------------------------------------------------------------------------

GROUPS: List[GridGroup] = [
    # ----- 科目视角专属（最左两栏）-----
    GridGroup(G_COST_CODE, "科目代码栏",  visible_modes={ViewMode.COST_CODE},
              bg="#E8ECEF", fg="#263238"),
    GridGroup(G_BUDGET,    "预算栏",      visible_modes={ViewMode.COST_CODE},
              bg="#F1ECE3", fg="#5D4037"),
    GridGroup(G_SUBJECT_DYNAMIC, "动态成本汇总栏", visible_modes={ViewMode.COST_CODE},
              bg="#E3EFE0", fg="#2E5331"),
    # ----- 合约视角列序（cost_code 视角也复用这套）-----
    GridGroup(G_PLAN,      "合约规划栏",
              visible_modes={ViewMode.COST_CODE, ViewMode.CONTRACT},
              bg="#FFF4E0", fg="#7C5E2C"),
    GridGroup(G_CONTRACT,  "合同栏",
              visible_modes={ViewMode.COST_CODE, ViewMode.CONTRACT},
              bg="#DCE7F7", fg="#1A3A6C"),
    GridGroup(G_DYN_CODE,  "动态成本",
              visible_modes={ViewMode.COST_CODE, ViewMode.CONTRACT, ViewMode.FLOW},
              bg="#E3EFE0", fg="#2E5331"),
    GridGroup(G_PAYMENT,   "付款信息栏",
              visible_modes={ViewMode.COST_CODE, ViewMode.CONTRACT, ViewMode.FLOW},
              bg="#E2F2EF", fg="#0F4C46"),
    GridGroup(G_PAY_RATIO, "付款比例栏",
              visible_modes={ViewMode.COST_CODE, ViewMode.CONTRACT},
              bg="#FBEEE2", fg="#8A4A1A"),
    GridGroup(G_REMAIN,    "剩余未付款栏",
              visible_modes={ViewMode.COST_CODE, ViewMode.CONTRACT},
              bg="#F7E6E6", fg="#8A1A1A"),
    GridGroup(G_DOWNLOAD,  "下载信息栏",
              visible_modes={ViewMode.COST_CODE, ViewMode.CONTRACT, ViewMode.FLOW, ViewMode.SUPPLIER},
              bg="#EEE6F4", fg="#4A1F70"),
    GridGroup(G_ANALYSIS,  "指标分析",
              visible_modes={ViewMode.METRICS},
              bg="#E8F0FE", fg="#174EA6"),
    GridGroup(G_SUPPLIER, "供应商项目横向",
              visible_modes={ViewMode.SUPPLIER},
              bg="#E8F0FE", fg="#174EA6"),
    GridGroup(G_FEE, "费用类别",
              visible_modes={ViewMode.FEE_CATEGORY},
              bg="#E8ECEF", fg="#263238"),
    GridGroup(G_FEE_BUDGET, "预算栏",
              visible_modes={ViewMode.FEE_CATEGORY},
              bg="#F1ECE3", fg="#5D4037"),
    GridGroup(G_FEE_CONTRACT, "合同栏",
              visible_modes={ViewMode.FEE_CATEGORY},
              bg="#DCE7F7", fg="#1A3A6C"),
    GridGroup(G_FEE_DYNAMIC, "动态成本栏",
              visible_modes={ViewMode.FEE_CATEGORY},
              bg="#E3EFE0", fg="#2E5331"),
    GridGroup(G_SUMMARY_PROJECT, "项目信息",
              visible_modes={ViewMode.COST_SUMMARY},
              bg="#E8ECEF", fg="#263238"),
    GridGroup(G_SUMMARY_COST, "成本汇总",
              visible_modes={ViewMode.COST_SUMMARY},
              bg="#E3EFE0", fg="#2E5331"),
    GridGroup(G_SUMMARY_PAYMENT, "付款情况",
              visible_modes={ViewMode.COST_SUMMARY},
              bg="#E2F2EF", fg="#0F4C46"),
    GridGroup(G_SUMMARY_STATUS, "映射/超支",
              visible_modes={ViewMode.COST_SUMMARY},
              bg="#FBEEE2", fg="#8A4A1A"),
    GridGroup(G_PROJECT_INFO_BASE, "项目基础信息",
              visible_modes={ViewMode.PROJECT_INFO},
              bg="#E8ECEF", fg="#263238"),
    GridGroup(G_PROJECT_INFO_MAIN, "主屋面积录入",
              visible_modes={ViewMode.PROJECT_INFO},
              bg="#E3EFE0", fg="#2E5331"),
    GridGroup(G_PROJECT_INFO_ADU, "ADU 面积录入",
              visible_modes={ViewMode.PROJECT_INFO},
              bg="#E2F2EF", fg="#0F4C46"),
    GridGroup(G_PROJECT_INFO_FORMULA, "面积公式",
              visible_modes={ViewMode.PROJECT_INFO},
              bg="#FFF4E0", fg="#7C5E2C"),
]


COLUMNS: List[GridColumn] = [
    # ----- 科目代码栏 (cost_code view only) -----
    GridColumn("cc_code",        "Cost Code",       G_COST_CODE, editable=False, width=110,
               visible_modes={ViewMode.COST_CODE}),
    GridColumn("cc_desc",        "Code Description", G_COST_CODE, editable=False, width=180,
               visible_modes={ViewMode.COST_CODE}),
    GridColumn("cc_desc_zh",     "科目中文描述",     G_COST_CODE, editable=False, width=150,
               visible_modes={ViewMode.COST_CODE}),

    # ----- 预算栏 (cost_code view only) -----
    GridColumn("bg_item",        "预算清单项", G_BUDGET, editable=True,  width=150,
               visible_modes={ViewMode.COST_CODE}),
    GridColumn("bg_desc",        "清单说明",   G_BUDGET, editable=True,  width=180,
               visible_modes={ViewMode.COST_CODE}),
    GridColumn("bg_qty",         "工程量",   G_BUDGET, editable=True,  align="right", width=80,
               visible_modes={ViewMode.COST_CODE}),
    GridColumn("bg_unit",        "单位",     G_BUDGET, editable=True,  width=70,
               visible_modes={ViewMode.COST_CODE}, dropdown="units"),
    GridColumn("bg_price",       "单价",     G_BUDGET, editable=True,  align="right", width=90,
               visible_modes={ViewMode.COST_CODE}, is_amount=True),
    GridColumn("bg_amount",      "预算金额", G_BUDGET, editable=True,  align="right", width=110,
               visible_modes={ViewMode.COST_CODE}, is_amount=True),
    GridColumn("bg_remark",      "预算备注", G_BUDGET, editable=True,  width=160,
               visible_modes={ViewMode.COST_CODE}),

    # ----- 动态成本汇总栏 (cost_code view only) -----
    # 4 列从原 G_BUDGET 中迁出：这几列在语义上属于动态成本，不再随预算栏一起折叠/隐藏。
    GridColumn("subject_dynamic_cost", "动态成本", G_SUBJECT_DYNAMIC, editable=False,
               align="right", width=120, visible_modes={ViewMode.COST_CODE}, is_amount=True),
    GridColumn("subject_incurred_dynamic_cost", "已发生成本", G_SUBJECT_DYNAMIC, editable=False,
               align="right", width=140, visible_modes={ViewMode.COST_CODE}, is_amount=True),
    GridColumn("subject_unincurred_dynamic_cost", "待发生成本", G_SUBJECT_DYNAMIC, editable=True,
               align="right", width=140, visible_modes={ViewMode.COST_CODE}, is_amount=True),
    GridColumn("subject_unincurred_remark", "待发生成本备注", G_SUBJECT_DYNAMIC, editable=True,
               width=180, visible_modes={ViewMode.COST_CODE}),

    # ----- 合约规划栏 (项目 8 — 新增) -----
    GridColumn("contract_planned_no", "合约规划编号", G_PLAN,
               editable=True, width=130,
               visible_modes={ViewMode.COST_CODE, ViewMode.CONTRACT}),
    GridColumn("contract_planned_name", "合约规划名称", G_PLAN,
               editable=True, width=160,
               visible_modes={ViewMode.COST_CODE, ViewMode.CONTRACT}),
    GridColumn("contract_planned", "合约规划金额", G_PLAN,
               editable=True, align="right", width=130, is_amount=True,
               visible_modes={ViewMode.COST_CODE, ViewMode.CONTRACT}),
    GridColumn("incurred_dynamic_cost", "已发生成本", G_PLAN,
               editable=False, align="right", width=140, is_amount=True,
               visible_modes={ViewMode.CONTRACT}),

    # ----- 合同栏 -----
    GridColumn("contract_name",     "合同名称",         G_CONTRACT, editable=True, width=160,
               visible_modes={ViewMode.COST_CODE, ViewMode.CONTRACT}),
    GridColumn("contract_total",    "合同金额合计",     G_CONTRACT, editable=False, align="right",
               width=130, is_amount=True,
               visible_modes=set()),
    GridColumn("contract_amount",   "主合同/变更合同金额", G_CONTRACT, editable=True, align="right",
               width=170, is_amount=True,
               visible_modes={ViewMode.COST_CODE, ViewMode.CONTRACT}),
    GridColumn("contract_split_subject", "合同拆分科目", G_CONTRACT, editable=True, width=180,
               dropdown="cost_codes",
               visible_modes={ViewMode.CONTRACT}),
    GridColumn("contract_split_amount", "合同金额拆分", G_CONTRACT, editable=True, align="right",
               width=130, is_amount=True,
               visible_modes={ViewMode.CONTRACT}),
    GridColumn("contract_kind",     "主合同/变更合同",     G_CONTRACT, editable=True, width=130,
               dropdown="contract_kind",
               visible_modes={ViewMode.COST_CODE, ViewMode.CONTRACT}),
    GridColumn("contract_standalone", "变更单独执行",    G_CONTRACT, editable=True, width=110,
               dropdown="yes_no",
               visible_modes={ViewMode.COST_CODE, ViewMode.CONTRACT}),

    # ----- 供应商视角首列 -----
    GridColumn("vendor_id", "Vendor ID", G_PAYMENT, editable=False, width=110,
               visible_modes={ViewMode.SUPPLIER}),
    GridColumn("supplier_name", "收款单位", G_PAYMENT, editable=False, width=180,
               visible_modes={ViewMode.SUPPLIER}),

    # ----- 动态成本Cost Code (项目 8 — 单列组，所有视角都显示) -----
    GridColumn("sw_cost_code",   "流程Cost Code", G_DYN_CODE, editable=True, width=220,
               dropdown="cost_codes", multi_select=True,
               visible_modes={ViewMode.COST_CODE, ViewMode.CONTRACT, ViewMode.FLOW}),

    # ----- 付款信息栏 (Phase 2.1 — all visible in FLOW mode too) -----
    GridColumn("flow_detail",   "流程详情",       G_PAYMENT, editable=False, width=260,
               visible_modes={ViewMode.COST_CODE, ViewMode.CONTRACT, ViewMode.FLOW, ViewMode.SUPPLIER}),
    GridColumn("flow_amount",   "流程金额",       G_PAYMENT, editable=False, align="right",
               width=110, is_amount=True,
               visible_modes={ViewMode.COST_CODE, ViewMode.CONTRACT, ViewMode.FLOW, ViewMode.SUPPLIER}),
    GridColumn("split_amount",  "识别拆分金额",       G_PAYMENT, editable=True, align="right",
               width=110, is_amount=True,
               visible_modes={ViewMode.COST_CODE, ViewMode.CONTRACT, ViewMode.FLOW, ViewMode.SUPPLIER}),
    GridColumn("payer",         "流程付款单位",       G_PAYMENT, editable=False, width=140,
               visible_modes={ViewMode.COST_CODE, ViewMode.CONTRACT, ViewMode.FLOW, ViewMode.SUPPLIER}),
    GridColumn("payee",         "流程收款单位",       G_PAYMENT, editable=False, width=140,
               visible_modes={ViewMode.COST_CODE, ViewMode.CONTRACT, ViewMode.FLOW, ViewMode.SUPPLIER}),
    # 识别收款单位紧跟流程收款单位，便于核对 (owner 2026-06-06)。双击可人工确认/修改(②)。
    GridColumn("recognized_vendor_name",  "识别收款单位", G_PAYMENT, editable=True, width=160,
               dropdown="vendors",
               visible_modes={ViewMode.COST_CODE, ViewMode.CONTRACT, ViewMode.FLOW, ViewMode.SUPPLIER}),
    GridColumn("project_name",  "流程项目名称",       G_PAYMENT, editable=True, width=200,
               dropdown="projects",
               visible_modes={ViewMode.COST_CODE, ViewMode.CONTRACT, ViewMode.FLOW, ViewMode.SUPPLIER}),
    # 识别项目名称紧跟流程项目名称；多义/识别不出标黄待确认 (可双击改 — 见 editing)。
    GridColumn("recognized_project_name", "识别项目名称", G_PAYMENT, editable=True, width=180,
               dropdown="projects",
               visible_modes={ViewMode.COST_CODE, ViewMode.CONTRACT, ViewMode.FLOW, ViewMode.SUPPLIER}),
    GridColumn("flow_type",     "流程类型",       G_PAYMENT, editable=False, width=120,
               visible_modes={ViewMode.COST_CODE, ViewMode.CONTRACT, ViewMode.FLOW, ViewMode.SUPPLIER}),
    GridColumn("request_no",    "流程编号或时间",  G_PAYMENT, editable=False, width=170,
               visible_modes={ViewMode.COST_CODE, ViewMode.CONTRACT, ViewMode.FLOW, ViewMode.SUPPLIER}),
    GridColumn("flow_status",   "流程状态",       G_PAYMENT, editable=False, width=110,
               visible_modes={ViewMode.COST_CODE, ViewMode.CONTRACT, ViewMode.FLOW, ViewMode.SUPPLIER}),
    GridColumn("attachment",    "流程附件及数量",  G_PAYMENT, editable=False, width=130,
               visible_modes={ViewMode.COST_CODE, ViewMode.CONTRACT, ViewMode.FLOW, ViewMode.SUPPLIER}),
    GridColumn("split_row_type","流程拆分行",     G_PAYMENT, editable=False, width=100,
               visible_modes={ViewMode.COST_CODE, ViewMode.CONTRACT, ViewMode.FLOW, ViewMode.SUPPLIER}),
    GridColumn("split_basis",   "拆分金额依据",   G_PAYMENT, editable=False, width=130,
               visible_modes={ViewMode.COST_CODE, ViewMode.CONTRACT, ViewMode.FLOW, ViewMode.SUPPLIER}),
    GridColumn("remark",        "备注",          G_PAYMENT, editable=True, width=200,
               visible_modes={ViewMode.COST_CODE, ViewMode.CONTRACT, ViewMode.FLOW, ViewMode.SUPPLIER}),
    GridColumn("adjustment_log", "调整记录",      G_PAYMENT, editable=False, width=260,
               visible_modes={ViewMode.COST_CODE, ViewMode.CONTRACT, ViewMode.FLOW, ViewMode.SUPPLIER}),

    # ----- 付款比例栏 -----
    GridColumn("paid_total",    "累计已付款",     G_PAY_RATIO, editable=False, align="right",
               width=120, is_amount=True,
               visible_modes={ViewMode.COST_CODE, ViewMode.CONTRACT}),
    GridColumn("paid_ratio",    "累计已付款比例", G_PAY_RATIO, editable=False, align="right",
               width=120, is_percent=True,
               visible_modes={ViewMode.COST_CODE, ViewMode.CONTRACT}),

    # ----- 剩余未付款栏 -----
    GridColumn("remain_amount", "剩余未付款",     G_REMAIN, editable=False, align="right",
               width=120, is_amount=True,
               visible_modes={ViewMode.COST_CODE, ViewMode.CONTRACT}),
    GridColumn("remain_ratio",  "剩余未付款比例", G_REMAIN, editable=False, align="right",
               width=120, is_percent=True,
               visible_modes={ViewMode.COST_CODE, ViewMode.CONTRACT}),
    GridColumn("over_paid",     "是否超付",       G_REMAIN, editable=False, width=80,
               visible_modes={ViewMode.COST_CODE, ViewMode.CONTRACT}),

    # ----- 下载信息栏 (also FLOW) -----
    GridColumn("download_info", "流程下载信息",   G_DOWNLOAD, editable=False, width=160,
               visible_modes={ViewMode.COST_CODE, ViewMode.CONTRACT, ViewMode.FLOW, ViewMode.SUPPLIER}),
    GridColumn("supplier_mapped_names", "映射供应商", G_DOWNLOAD, editable=False, width=220,
               visible_modes={ViewMode.SUPPLIER}),
    GridColumn("supplier_projects", "项目横向", G_SUPPLIER, editable=False, width=260,
               visible_modes={ViewMode.SUPPLIER}),
    GridColumn("supplier_project_flow_counts", "各项目流程数", G_SUPPLIER, editable=False, align="right", width=130,
               visible_modes={ViewMode.SUPPLIER}),
    GridColumn("supplier_project_amounts", "各项目流程金额", G_SUPPLIER, editable=False, align="right", width=180,
               visible_modes={ViewMode.SUPPLIER}),
    GridColumn("supplier_project_split_amounts", "各项目拆分金额", G_SUPPLIER, editable=False, align="right", width=180,
               visible_modes={ViewMode.SUPPLIER}),

    # ----- 供应商 / 指标分析 -----
    GridColumn("supplier_flow_count", "流程数量", G_SUPPLIER, editable=False, align="right", width=90,
               visible_modes={ViewMode.SUPPLIER}),
    GridColumn("metric_project", "项目", G_ANALYSIS, editable=False, width=180,
               visible_modes=set()),
    GridColumn("metric_cc_code", "Cost Code", G_ANALYSIS, editable=False, width=110,
               visible_modes={ViewMode.METRICS}),
    GridColumn("metric_cc_desc", "Code Description", G_ANALYSIS, editable=False, width=190,
               visible_modes={ViewMode.METRICS}),
    GridColumn("metric_cc_desc_zh", "科目中文描述", G_ANALYSIS, editable=False, width=160,
               visible_modes={ViewMode.METRICS}),
    GridColumn("metric_qty", "指标工程量", G_ANALYSIS, editable=True, align="right", width=110,
               visible_modes={ViewMode.METRICS}),
    GridColumn("metric_unit", "指标单位", G_ANALYSIS, editable=True, width=90,
               visible_modes={ViewMode.METRICS}, dropdown="units"),
    GridColumn("metric_area_type", "面积类型", G_ANALYSIS, editable=True, width=160,
               visible_modes={ViewMode.METRICS}, dropdown="area_types"),
    GridColumn("metric_area", "面积", G_ANALYSIS, editable=True, align="right", width=110,
               visible_modes={ViewMode.METRICS}),
    GridColumn("metric_budget_amount", "预算金额", G_ANALYSIS, editable=False, align="right", width=120,
               visible_modes={ViewMode.METRICS}, is_amount=True),
    GridColumn("budget_unit_metric", "预算单价指标", G_ANALYSIS, editable=False, align="right", width=120,
               visible_modes={ViewMode.METRICS}),
    GridColumn("metric_dynamic_cost", "动态成本", G_ANALYSIS, editable=False, align="right", width=120,
               visible_modes={ViewMode.METRICS}, is_amount=True),
    GridColumn("dynamic_unit_metric", "动态成本单价指标", G_ANALYSIS, editable=False, align="right", width=150,
               visible_modes={ViewMode.METRICS}),
    GridColumn("budget_area_metric", "预算单方指标", G_ANALYSIS, editable=False, align="right", width=120,
               visible_modes={ViewMode.METRICS}),
    GridColumn("dynamic_area_metric", "动态成本单方指标", G_ANALYSIS, editable=False, align="right", width=150,
               visible_modes={ViewMode.METRICS}),

    # ----- 人工 / 材料 / 分包商 / 其他费用视角 -----
    GridColumn("fee_category", "人工/材料/分包类别", G_FEE, editable=False, width=170,
               visible_modes={ViewMode.FEE_CATEGORY}),
    GridColumn("fee_cc_code", "Cost Code", G_FEE, editable=False, width=110,
               visible_modes={ViewMode.FEE_CATEGORY}),
    GridColumn("fee_cc_desc", "Code Description", G_FEE, editable=False, width=190,
               visible_modes={ViewMode.FEE_CATEGORY}),
    GridColumn("fee_cc_desc_zh", "科目中文描述", G_FEE, editable=False, width=160,
               visible_modes={ViewMode.FEE_CATEGORY}),
    GridColumn("fee_budget_amount", "预算金额", G_FEE_BUDGET, editable=False, align="right",
               width=130, visible_modes={ViewMode.FEE_CATEGORY}, is_amount=True),
    GridColumn("fee_contract_amount", "合同金额", G_FEE_CONTRACT, editable=False, align="right",
               width=130, visible_modes={ViewMode.FEE_CATEGORY}, is_amount=True),
    GridColumn("fee_incurred_dynamic_cost", "已发生成本", G_FEE_DYNAMIC, editable=False,
               align="right", width=140, visible_modes={ViewMode.FEE_CATEGORY}, is_amount=True),
    GridColumn("fee_unincurred_dynamic_cost", "待发生成本", G_FEE_DYNAMIC, editable=False,
               align="right", width=140, visible_modes={ViewMode.FEE_CATEGORY}, is_amount=True),
    GridColumn("fee_dynamic_cost", "动态成本", G_FEE_DYNAMIC, editable=False, align="right",
               width=130, visible_modes={ViewMode.FEE_CATEGORY}, is_amount=True),
    GridColumn("fee_notes", "口径说明", G_FEE_DYNAMIC, editable=False, width=260,
               visible_modes={ViewMode.FEE_CATEGORY}),

    # ----- 项目信息表 -----
    GridColumn("project_info_project_id", "项目编号", G_PROJECT_INFO_BASE, editable=False, width=110,
               visible_modes={ViewMode.PROJECT_INFO}, field_key="project_id"),
    GridColumn("project_info_project_name", "项目名称", G_PROJECT_INFO_BASE, editable=False, width=220,
               visible_modes={ViewMode.PROJECT_INFO}, field_key="project_name"),
    GridColumn("project_info_project_type", "项目类型", G_PROJECT_INFO_BASE, editable=False, width=110,
               visible_modes={ViewMode.PROJECT_INFO}, field_key="project_type"),
    GridColumn("project_info_cost_owner", "成本经办人", G_PROJECT_INFO_BASE, editable=False, width=120,
               visible_modes={ViewMode.PROJECT_INFO}, field_key="cost_owner"),
    GridColumn("project_info_latest_progress", "最新进度", G_PROJECT_INFO_BASE, editable=False, width=120,
               visible_modes={ViewMode.PROJECT_INFO}, field_key="latest_progress"),
    GridColumn("project_info_area_type", "面积类型", G_PROJECT_INFO_BASE, editable=False, width=110,
               visible_modes={ViewMode.PROJECT_INFO}, dropdown="project_area_types", field_key="project_area_type"),
    GridColumn("project_info_house_type", "House Type", G_PROJECT_INFO_BASE, editable=False, width=110,
               visible_modes={ViewMode.PROJECT_INFO}, field_key="house_type"),
    GridColumn("project_info_floor_count", "楼层数", G_PROJECT_INFO_BASE, editable=False, align="right", width=90,
               visible_modes={ViewMode.PROJECT_INFO}, field_key="floor_count"),
    GridColumn("project_info_main_living_area", "主屋 Living", G_PROJECT_INFO_MAIN, editable=False, align="right", width=110,
               visible_modes={ViewMode.PROJECT_INFO}, field_key="main_living_area"),
    GridColumn("project_info_main_floor_1_area", "主屋 1F", G_PROJECT_INFO_MAIN, editable=False, align="right", width=100,
               visible_modes={ViewMode.PROJECT_INFO}, field_key="main_floor_1_area"),
    GridColumn("project_info_main_floor_2_area", "主屋 2F", G_PROJECT_INFO_MAIN, editable=False, align="right", width=100,
               visible_modes={ViewMode.PROJECT_INFO}, field_key="main_floor_2_area"),
    GridColumn("project_info_main_garage_area", "主屋 Garage", G_PROJECT_INFO_MAIN, editable=False, align="right", width=110,
               visible_modes={ViewMode.PROJECT_INFO}, field_key="main_garage_area"),
    GridColumn("project_info_main_porch_area", "主屋 Porch", G_PROJECT_INFO_MAIN, editable=False, align="right", width=110,
               visible_modes={ViewMode.PROJECT_INFO}, field_key="main_porch_area"),
    GridColumn("project_info_main_balcony_deck_area", "主屋 Balcony/Deck", G_PROJECT_INFO_MAIN, editable=False, align="right", width=150,
               visible_modes={ViewMode.PROJECT_INFO}, field_key="main_balcony_deck_area"),
    GridColumn("project_info_main_exterior_wall_area", "主屋外墙", G_PROJECT_INFO_MAIN, editable=False, align="right", width=110,
               visible_modes={ViewMode.PROJECT_INFO}, field_key="main_exterior_wall_area"),
    GridColumn("project_info_main_roof_area", "主屋屋顶", G_PROJECT_INFO_MAIN, editable=False, align="right", width=110,
               visible_modes={ViewMode.PROJECT_INFO}, field_key="main_roof_area"),
    GridColumn("project_info_adu_living_area", "ADU Living", G_PROJECT_INFO_ADU, editable=False, align="right", width=110,
               visible_modes={ViewMode.PROJECT_INFO}, field_key="adu_living_area"),
    GridColumn("project_info_adu_garage_area", "ADU Garage", G_PROJECT_INFO_ADU, editable=False, align="right", width=110,
               visible_modes={ViewMode.PROJECT_INFO}, field_key="adu_garage_area"),
    GridColumn("project_info_adu_porch_area", "ADU Porch", G_PROJECT_INFO_ADU, editable=False, align="right", width=110,
               visible_modes={ViewMode.PROJECT_INFO}, field_key="adu_porch_area"),
    GridColumn("project_info_adu_balcony_deck_area", "ADU Balcony/Deck", G_PROJECT_INFO_ADU, editable=False, align="right", width=150,
               visible_modes={ViewMode.PROJECT_INFO}, field_key="adu_balcony_deck_area"),
    GridColumn("project_info_main_building_area", "主屋建筑面积", G_PROJECT_INFO_FORMULA, editable=False, align="right", width=130,
               visible_modes={ViewMode.PROJECT_INFO}, field_key="main_building_area"),
    GridColumn("project_info_adu_building_area", "ADU 建筑面积", G_PROJECT_INFO_FORMULA, editable=False, align="right", width=130,
               visible_modes={ViewMode.PROJECT_INFO}, field_key="adu_building_area"),
    GridColumn("project_info_building_area", "总建筑面积", G_PROJECT_INFO_FORMULA, editable=False, align="right", width=120,
               visible_modes={ViewMode.PROJECT_INFO}, field_key="building_area"),
    GridColumn("project_info_living_area", "Living Area", G_PROJECT_INFO_FORMULA, editable=False, align="right", width=120,
               visible_modes={ViewMode.PROJECT_INFO}, field_key="living_area"),
    GridColumn("project_info_garage_area", "Garage Area", G_PROJECT_INFO_FORMULA, editable=False, align="right", width=120,
               visible_modes={ViewMode.PROJECT_INFO}, field_key="garage_area"),
    GridColumn("project_info_porch_balcony_deck_area", "Porch/Balcony/Deck", G_PROJECT_INFO_FORMULA, editable=False, align="right", width=160,
               visible_modes={ViewMode.PROJECT_INFO}, field_key="porch_balcony_deck_area"),
    GridColumn("project_info_exterior_wall_area", "Exterior Wall", G_PROJECT_INFO_FORMULA, editable=False, align="right", width=130,
               visible_modes={ViewMode.PROJECT_INFO}, field_key="exterior_wall_area"),
    GridColumn("project_info_roof_area", "Roof Area", G_PROJECT_INFO_FORMULA, editable=False, align="right", width=120,
               visible_modes={ViewMode.PROJECT_INFO}, field_key="roof_area"),

    # ----- 跨项目成本汇总视角 -----
    GridColumn("summary_project_id", "项目编号", G_SUMMARY_PROJECT, editable=False, width=110,
               visible_modes={ViewMode.COST_SUMMARY}),
    GridColumn("summary_project_name", "项目名称", G_SUMMARY_PROJECT, editable=False, width=220,
               visible_modes={ViewMode.COST_SUMMARY}),
    GridColumn("summary_project_type", "项目类型", G_SUMMARY_PROJECT, editable=False, width=110,
               visible_modes={ViewMode.COST_SUMMARY}),
    GridColumn("summary_cost_owner", "成本经办人", G_SUMMARY_PROJECT, editable=False, width=120,
               visible_modes={ViewMode.COST_SUMMARY}),
    GridColumn("summary_latest_progress", "最新进度", G_SUMMARY_PROJECT, editable=False, width=120,
               visible_modes={ViewMode.COST_SUMMARY}),
    GridColumn("summary_area_type", "面积类型", G_SUMMARY_PROJECT, editable=False, width=110,
               visible_modes={ViewMode.COST_SUMMARY}),
    GridColumn("summary_area", "面积", G_SUMMARY_PROJECT, editable=False, align="right", width=100,
               visible_modes={ViewMode.COST_SUMMARY}),
    GridColumn("summary_budget_amount", "预算金额", G_SUMMARY_COST, editable=False, align="right", width=120,
               visible_modes={ViewMode.COST_SUMMARY}, is_amount=True),
    GridColumn("summary_budget_unit_metric", "预算单方指标", G_SUMMARY_COST, editable=False, align="right", width=130,
               visible_modes={ViewMode.COST_SUMMARY}),
    GridColumn("summary_dynamic_cost", "动态成本", G_SUMMARY_COST, editable=False, align="right", width=120,
               visible_modes={ViewMode.COST_SUMMARY}, is_amount=True),
    GridColumn("summary_dynamic_unit_metric", "动态单方指标", G_SUMMARY_COST, editable=False, align="right", width=130,
               visible_modes={ViewMode.COST_SUMMARY}),
    GridColumn("summary_incurred_cost", "已发生成本", G_SUMMARY_COST, editable=False, align="right", width=120,
               visible_modes={ViewMode.COST_SUMMARY}, is_amount=True),
    GridColumn("summary_pending_cost", "待发生成本", G_SUMMARY_COST, editable=False, align="right", width=120,
               visible_modes={ViewMode.COST_SUMMARY}, is_amount=True),
    GridColumn("summary_pending_cost_note", "待发生成本备注", G_SUMMARY_COST, editable=False, width=170,
               visible_modes={ViewMode.COST_SUMMARY}),
    GridColumn("summary_budget_overrun", "预算超支", G_SUMMARY_STATUS, editable=False, align="right", width=120,
               visible_modes={ViewMode.COST_SUMMARY}, is_amount=True),
    GridColumn("summary_paid_amount", "累计已付款", G_SUMMARY_PAYMENT, editable=False, align="right", width=120,
               visible_modes={ViewMode.COST_SUMMARY}, is_amount=True),
    GridColumn("summary_paid_dynamic_ratio", "付款/动态比例", G_SUMMARY_PAYMENT, editable=False, align="right", width=120,
               visible_modes={ViewMode.COST_SUMMARY}, is_percent=True),
    GridColumn("summary_remaining_payment", "剩余未付款", G_SUMMARY_PAYMENT, editable=False, align="right", width=120,
               visible_modes={ViewMode.COST_SUMMARY}, is_amount=True),
    GridColumn("summary_weekly_report", "成本周报", G_SUMMARY_STATUS, editable=False, width=110,
               visible_modes={ViewMode.COST_SUMMARY}),
    GridColumn("summary_mapping_status", "映射状态", G_SUMMARY_STATUS, editable=False, width=170,
               visible_modes={ViewMode.COST_SUMMARY}),
    GridColumn("summary_source_project_tokens", "Source Project Tokens", G_SUMMARY_STATUS, editable=False, width=240,
               visible_modes={ViewMode.COST_SUMMARY}),
]


COLUMN_BY_KEY = {c.key: c for c in COLUMNS}
GROUP_BY_ID = {g.group_id: g for g in GROUPS}

# ② 管理员放开的「数据列」白名单：默认 editable=False、但属于可手改的原始流程数据、
# 且 _v2_write_cell 有对应写回逻辑的列。管理员模式下这些列变可编辑（其它默认可编辑列
# 不受影响）。采用白名单（而非"除计算列外全开"）以确保只放开有写回链路的数据列，
# 不会把流程详情/附件/状态等合成或派生列变成"假可编辑"。
# 识别项目名称(recognized_project_name) 的写回在 1C-2 提交5 接好后再加入本集合。
ADMIN_EDITABLE_KEYS = {
    "flow_amount",  # 流程金额 → schema amount（owner 要改源数据脏值，如 23万亿→26500）
    "payer",        # 流程付款单位
    "payee",        # 流程收款单位（原本仅在为空时可补充，管理员可随时改）
}


def visible_columns(mode: ViewMode, hidden_keys: Optional[Set[str]] = None) -> List[GridColumn]:
    hidden = set(hidden_keys or ())
    return [c for c in COLUMNS if c.visible_in(mode) and c.key not in hidden]


def visible_groups(mode: ViewMode, hidden_keys: Optional[Set[str]] = None) -> List[GridGroup]:
    cols = visible_columns(mode, hidden_keys)
    groups_with_cols = {c.group_id for c in cols}
    return [g for g in GROUPS if g.group_id in groups_with_cols]


def column_span_for_group(group_id: str, cols: Sequence[GridColumn]) -> Tuple[int, int]:
    """Return (start_idx, span) for a group within ``cols``. (0,0) if absent."""
    start = -1
    end = -1
    for i, c in enumerate(cols):
        if c.group_id == group_id:
            if start == -1:
                start = i
            end = i
    if start == -1:
        return (0, 0)
    return (start, end - start + 1)


# ---------------------------------------------------------------------------
# 多项目横向矩阵视图 (Matrix mode)
# ---------------------------------------------------------------------------
#
# 当用户在 ProjectFilterWidget 里勾选了 >=2 个项目，并切换到供应商 / 指标 /
# 合约 / 科目视角时，列结构由静态 schema 切换成「锚定列 + 每个项目一组 +/-
# 折叠列 + 合计列」的矩阵。矩阵列的 group_id / column.key 全部在运行时生成；
# Grid 通过 set_matrix_columns(cols, groups) 把生成好的列和组直接喂给 GridModel
# 和 GroupedHeader，因此这里只负责构造，不修改全局 GROUPS / COLUMNS。

MATRIX_GROUP_PREFIX = "matrix_proj_"
MATRIX_TOTAL_GROUP = "matrix_totals"
MATRIX_KEY_PREFIX = "matrix__"
MATRIX_PROJECT_KEY = "matrix_project_name"
MATRIX_PROJECT_GROUP = "matrix_anchor_band"
MATRIX_TOTAL_FLOW_KEY = "matrix__total__flow_amount"
MATRIX_TOTAL_SPLIT_KEY = "matrix__total__split_amount"

MATRIX_PALETTE: List[Tuple[str, str]] = [
    ("#DCE7F7", "#1A3A6C"),
    ("#E2F2EF", "#0F4C46"),
    ("#FBEEE2", "#8A4A1A"),
    ("#E3EFE0", "#2E5331"),
    ("#F7E6E6", "#8A1A1A"),
    ("#EEE6F4", "#4A1F70"),
    ("#FFF4E0", "#7C5E2C"),
    ("#FCE4EC", "#7A1F4A"),
]

# 每个视角的锚定列(矩阵最左侧,横跨所有项目)。这些列直接复用 COLUMNS 里的
# 现有定义,以保持 label / width 一致;若视角无现成可复用列,则会在
# build_matrix_columns 里临时构造同名 GridColumn。
MATRIX_ANCHOR_KEYS: Dict[ViewMode, List[str]] = {
    ViewMode.SUPPLIER: ["vendor_id", "supplier_name"],
    ViewMode.METRICS: ["metric_cc_code", "metric_cc_desc", "metric_cc_desc_zh"],
    ViewMode.CONTRACT: ["contract_name", "contract_kind"],
    ViewMode.COST_CODE: ["cc_code", "cc_desc", "cc_desc_zh"],
}

# 折叠态下每个项目展示的关键金额列(列 key 顺序即展示顺序)。
MATRIX_KEY_METRIC_KEYS: List[str] = ["flow_amount", "split_amount"]

# 展开态下每个项目额外展示的明细列。最终列 = 关键金额列 + 这里的额外列,
# 用户点击项目列头 +/- 在两套之间切换。这里的值是"默认值",CostFlow 可通过
# user_pref ``matrix_detail_keys_by_mode`` 整体覆盖某一视角的明细列列表。
MATRIX_DETAIL_KEYS: Dict[ViewMode, List[str]] = {
    ViewMode.SUPPLIER: [
        "supplier_flow_count", "flow_status", "flow_type", "payer", "remark",
    ],
    ViewMode.METRICS: [
        "metric_budget_amount", "metric_dynamic_cost",
        "budget_unit_metric", "dynamic_unit_metric",
        "budget_area_metric", "dynamic_area_metric",
    ],
    ViewMode.CONTRACT: [
        "contract_amount", "contract_planned", "paid_total", "remain_amount",
        "paid_ratio", "remain_ratio",
    ],
    ViewMode.COST_CODE: [
        "bg_amount", "subject_incurred_dynamic_cost",
        "subject_unincurred_dynamic_cost", "subject_dynamic_cost",
    ],
}

# 每个视角下"用户可选"的明细列候选集合(包含默认值 + 部分扩展项)。UI 中的
# "自定义展开明细列…"弹窗会读取这个集合渲染勾选项。label 留空则取
# COLUMN_BY_KEY[key].label。
MATRIX_DETAIL_AVAILABLE: Dict[ViewMode, List[Tuple[str, str]]] = {
    ViewMode.SUPPLIER: [
        ("supplier_flow_count", "流程数"),
        ("flow_status", "流程状态"),
        ("flow_type", "流程类型"),
        ("payer", "付款方"),
        ("remark", "备注"),
        ("flow_detail", "流程内容"),
    ],
    ViewMode.METRICS: [
        ("metric_budget_amount", "预算金额"),
        ("metric_dynamic_cost", "动态成本"),
        ("budget_unit_metric", "预算单价指标"),
        ("dynamic_unit_metric", "动态单价指标"),
        ("budget_area_metric", "预算单方指标"),
        ("dynamic_area_metric", "动态单方指标"),
    ],
    ViewMode.CONTRACT: [
        ("contract_amount", "合约金额"),
        ("contract_planned", "合约规划"),
        ("paid_total", "已付款"),
        ("remain_amount", "剩余金额"),
        ("paid_ratio", "已付比例"),
        ("remain_ratio", "剩余比例"),
    ],
    ViewMode.COST_CODE: [
        ("bg_amount", "预算金额"),
        ("subject_incurred_dynamic_cost", "已发生动态成本"),
        ("subject_unincurred_dynamic_cost", "待发生动态成本"),
        ("subject_dynamic_cost", "动态成本合计"),
        ("subject_unincurred_remark", "待发生备注"),
    ],
}


def is_matrix_supported(mode: ViewMode) -> bool:
    return mode in MATRIX_ANCHOR_KEYS


def matrix_project_column_key(project_index: int, leaf_key: str) -> str:
    return f"{MATRIX_KEY_PREFIX}{project_index}__{leaf_key}"


def matrix_project_group_id(project_index: int) -> str:
    return f"{MATRIX_GROUP_PREFIX}{project_index}"


def _clone_for_matrix(src: GridColumn, *, key: str, group_id: str, mode: ViewMode,
                     editable: bool = False) -> GridColumn:
    """复制一个静态 GridColumn 到矩阵列,改写 key / group_id / visible_modes。"""
    return GridColumn(
        key=key,
        label=src.label,
        group_id=group_id,
        editable=editable,
        width=src.width,
        align=src.align,
        visible_modes={mode},
        dropdown=None,
        multi_select=False,
        is_amount=src.is_amount,
        is_percent=src.is_percent,
        description=src.description,
    )


def build_matrix_columns(
    mode: ViewMode,
    project_names: Sequence[str],
    *,
    expanded_projects: Optional[Set[str]] = None,
    detail_keys: Optional[Sequence[str]] = None,
) -> Tuple[List[GridColumn], Dict[str, GridGroup]]:
    """构造多项目矩阵的运行时列 + 组。

    返回 ``(columns, groups_by_id)``。groups_by_id 只包含矩阵专属的运行时组,
    Grid 在合并到 GroupedHeader 时会优先用它,再回退到 GROUP_BY_ID。

    ``detail_keys`` 若提供 (含空列表) 则整体覆盖该视角的 ``MATRIX_DETAIL_KEYS``;
    传入 ``None`` 时仍读取静态默认值。
    """
    expanded = {n for n in (expanded_projects or set()) if n}
    cols: List[GridColumn] = []
    groups: Dict[str, GridGroup] = {}

    # 1) 锚定列 ---------------------------------------------------------
    anchor_group = GridGroup(
        MATRIX_PROJECT_GROUP, "主维度",
        visible_modes={mode}, bg="#E8ECEF", fg="#263238",
    )
    groups[MATRIX_PROJECT_GROUP] = anchor_group
    anchor_keys = MATRIX_ANCHOR_KEYS.get(mode, [])
    for key in anchor_keys:
        src = COLUMN_BY_KEY.get(key)
        if src is None:
            continue
        cols.append(_clone_for_matrix(src, key=key, group_id=MATRIX_PROJECT_GROUP, mode=mode))

    # 2) 每个项目一组 --------------------------------------------------
    if detail_keys is None:
        detail_keys = MATRIX_DETAIL_KEYS.get(mode, [])
    else:
        detail_keys = list(detail_keys)
    for idx, name in enumerate(project_names):
        group_id = matrix_project_group_id(idx)
        bg, fg = MATRIX_PALETTE[idx % len(MATRIX_PALETTE)]
        groups[group_id] = GridGroup(
            group_id, name or f"项目{idx + 1}",
            visible_modes={mode}, bg=bg, fg=fg,
        )
        is_expanded = (name in expanded)
        leaf_keys = list(MATRIX_KEY_METRIC_KEYS)
        if is_expanded:
            leaf_keys.extend(k for k in detail_keys if k not in leaf_keys)
        for leaf_key in leaf_keys:
            src = COLUMN_BY_KEY.get(leaf_key)
            if src is None:
                # 没有现成定义就生成一个最简单的右对齐金额列。
                cols.append(GridColumn(
                    key=matrix_project_column_key(idx, leaf_key),
                    label=leaf_key,
                    group_id=group_id,
                    editable=False,
                    width=120,
                    align="right",
                    visible_modes={mode},
                    is_amount=True,
                ))
                continue
            cols.append(_clone_for_matrix(
                src,
                key=matrix_project_column_key(idx, leaf_key),
                group_id=group_id,
                mode=mode,
            ))

    # 3) 合计列组 ------------------------------------------------------
    groups[MATRIX_TOTAL_GROUP] = GridGroup(
        MATRIX_TOTAL_GROUP, "合计",
        visible_modes={mode}, bg="#FFF8E1", fg="#3C2A00",
    )
    cols.append(GridColumn(
        key=MATRIX_TOTAL_FLOW_KEY, label="流程金额合计",
        group_id=MATRIX_TOTAL_GROUP, editable=False,
        width=140, align="right", visible_modes={mode}, is_amount=True,
    ))
    cols.append(GridColumn(
        key=MATRIX_TOTAL_SPLIT_KEY, label="流程拆分金额合计",
        group_id=MATRIX_TOTAL_GROUP, editable=False,
        width=160, align="right", visible_modes={mode}, is_amount=True,
    ))

    return cols, groups


def is_matrix_group_id(group_id: str) -> bool:
    return (
        group_id == MATRIX_TOTAL_GROUP
        or group_id == MATRIX_PROJECT_GROUP
        or group_id.startswith(MATRIX_GROUP_PREFIX)
    )


def parse_matrix_project_group_id(group_id: str) -> Optional[int]:
    """对 matrix_proj_<N> 返回 N;其它返回 None。"""
    if not group_id.startswith(MATRIX_GROUP_PREFIX):
        return None
    suffix = group_id[len(MATRIX_GROUP_PREFIX):]
    try:
        return int(suffix)
    except ValueError:
        return None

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


class ViewMode(str, Enum):
    COST_SUMMARY = "cost_summary"  # 跨项目成本汇总视角
    COST_CODE = "cost_code"   # 动态成本科目视角
    CONTRACT = "contract"     # 动态成本合约视角
    FLOW = "flow"             # 流程视角 (Phase 2.1) — flat single-group columns
    SUPPLIER = "supplier"     # 供应商视角
    METRICS = "metrics"       # 指标分析视角
    FEE_CATEGORY = "fee_category"  # 人工/材料/分包商/其他费用视角


# Group ids
G_COST_CODE = "cost_code_band"      # 科目代码栏  (cost_code view only)
G_BUDGET = "budget_band"            # 预算栏       (cost_code view only)
G_PLAN = "plan_band"                # 合约规划栏   (项目 8 — 新)
G_CONTRACT = "contract_band"        # 合同栏
G_DYN_CODE = "dyn_code_band"        # 动态成本     (项目 8 — 新单列组)
G_PAYMENT = "payment_band"          # 付款信息栏
G_PAY_RATIO = "pay_ratio_band"      # 付款比例栏
G_REMAIN = "remain_band"            # 剩余未付款栏
G_DOWNLOAD = "download_band"        # 下载信息栏
G_ANALYSIS = "analysis_band"        # 供应商 / 指标分析栏
G_FEE = "fee_band"                  # 费用类别栏
G_FEE_BUDGET = "fee_budget_band"    # 费用类别预算栏
G_FEE_CONTRACT = "fee_contract_band"  # 费用类别合同栏
G_FEE_DYNAMIC = "fee_dynamic_band"  # 费用类别动态成本栏
G_SUMMARY_PROJECT = "summary_project_band"
G_SUMMARY_COST = "summary_cost_band"
G_SUMMARY_PAYMENT = "summary_payment_band"
G_SUMMARY_STATUS = "summary_status_band"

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

    def visible_in(self, mode: ViewMode) -> bool:
        return mode in self.visible_modes


# ---------------------------------------------------------------------------
# Group + column registry — 项目 8 列结构
# ---------------------------------------------------------------------------

GROUPS: List[GridGroup] = [
    # ----- 科目视角专属（最左两栏）-----
    GridGroup(G_COST_CODE, "科目代码栏",  visible_modes={ViewMode.COST_CODE},
              bg="#E8ECEF", fg="#263238"),
    GridGroup(G_BUDGET,    "预算栏",      visible_modes={ViewMode.COST_CODE},
              bg="#F1ECE3", fg="#5D4037"),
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
    GridColumn("subject_dynamic_cost", "动态成本", G_BUDGET, editable=False, align="right",
               width=120, visible_modes={ViewMode.COST_CODE}, is_amount=True),
    GridColumn("subject_incurred_dynamic_cost", "已发生成本", G_BUDGET, editable=False,
               align="right", width=140, visible_modes={ViewMode.COST_CODE}, is_amount=True),
    GridColumn("subject_unincurred_dynamic_cost", "待发生成本", G_BUDGET, editable=True,
               align="right", width=140, visible_modes={ViewMode.COST_CODE}, is_amount=True),
    GridColumn("subject_unincurred_remark", "待发生成本备注", G_BUDGET, editable=True,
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
    GridColumn("sw_cost_code",   "动态成本Cost Code", G_DYN_CODE, editable=True, width=220,
               dropdown="cost_codes", multi_select=True,
               visible_modes={ViewMode.COST_CODE, ViewMode.CONTRACT, ViewMode.FLOW}),

    # ----- 付款信息栏 (Phase 2.1 — all visible in FLOW mode too) -----
    GridColumn("flow_detail",   "流程详情",       G_PAYMENT, editable=False, width=260,
               visible_modes={ViewMode.COST_CODE, ViewMode.CONTRACT, ViewMode.FLOW, ViewMode.SUPPLIER}),
    GridColumn("flow_amount",   "流程金额",       G_PAYMENT, editable=False, align="right",
               width=110, is_amount=True,
               visible_modes={ViewMode.COST_CODE, ViewMode.CONTRACT, ViewMode.FLOW, ViewMode.SUPPLIER}),
    GridColumn("split_amount",  "流程拆分金额",       G_PAYMENT, editable=True, align="right",
               width=110, is_amount=True,
               visible_modes={ViewMode.COST_CODE, ViewMode.CONTRACT, ViewMode.FLOW, ViewMode.SUPPLIER}),
    GridColumn("payer",         "付款单位",       G_PAYMENT, editable=False, width=140,
               visible_modes={ViewMode.COST_CODE, ViewMode.CONTRACT, ViewMode.FLOW, ViewMode.SUPPLIER}),
    GridColumn("payee",         "收款单位",       G_PAYMENT, editable=False, width=140,
               visible_modes={ViewMode.COST_CODE, ViewMode.CONTRACT, ViewMode.FLOW, ViewMode.SUPPLIER}),
    GridColumn("project_name",  "项目名称",       G_PAYMENT, editable=True, width=200,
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

    # ----- 供应商 / 指标分析 -----
    GridColumn("supplier_flow_count", "流程数量", G_ANALYSIS, editable=False, align="right", width=90,
               visible_modes=set()),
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

    # ----- 跨项目成本汇总视角 -----
    GridColumn("summary_project_id", "项目编号", G_SUMMARY_PROJECT, editable=False, width=110,
               visible_modes={ViewMode.COST_SUMMARY}),
    GridColumn("summary_project_name", "项目名称", G_SUMMARY_PROJECT, editable=False, width=220,
               visible_modes={ViewMode.COST_SUMMARY}),
    GridColumn("summary_area", "面积", G_SUMMARY_PROJECT, editable=False, align="right", width=100,
               visible_modes={ViewMode.COST_SUMMARY}),
    GridColumn("summary_budget", "预算", G_SUMMARY_COST, editable=False, align="right", width=120,
               visible_modes={ViewMode.COST_SUMMARY}, is_amount=True),
    GridColumn("summary_dynamic_cost", "动态成本", G_SUMMARY_COST, editable=False, align="right", width=120,
               visible_modes={ViewMode.COST_SUMMARY}, is_amount=True),
    GridColumn("summary_incurred_cost", "已发生成本", G_SUMMARY_COST, editable=False, align="right", width=120,
               visible_modes={ViewMode.COST_SUMMARY}, is_amount=True),
    GridColumn("summary_unincurred_cost", "待发生成本", G_SUMMARY_COST, editable=False, align="right", width=120,
               visible_modes={ViewMode.COST_SUMMARY}, is_amount=True),
    GridColumn("summary_area_unit_cost", "面积单方指标", G_SUMMARY_COST, editable=False, align="right", width=130,
               visible_modes={ViewMode.COST_SUMMARY}),
    GridColumn("summary_paid", "累计已付款", G_SUMMARY_PAYMENT, editable=False, align="right", width=120,
               visible_modes={ViewMode.COST_SUMMARY}, is_amount=True),
    GridColumn("summary_remain", "剩余未付款", G_SUMMARY_PAYMENT, editable=False, align="right", width=120,
               visible_modes={ViewMode.COST_SUMMARY}, is_amount=True),
    GridColumn("summary_payment_ratio", "付款比例", G_SUMMARY_PAYMENT, editable=False, align="right", width=100,
               visible_modes={ViewMode.COST_SUMMARY}, is_percent=True),
    GridColumn("summary_over_budget", "超支金额", G_SUMMARY_STATUS, editable=False, align="right", width=120,
               visible_modes={ViewMode.COST_SUMMARY}, is_amount=True),
    GridColumn("summary_over_budget_ratio", "超支比例", G_SUMMARY_STATUS, editable=False, align="right", width=100,
               visible_modes={ViewMode.COST_SUMMARY}, is_percent=True),
    GridColumn("summary_mapping_status", "映射状态", G_SUMMARY_STATUS, editable=False, width=170,
               visible_modes={ViewMode.COST_SUMMARY}),
    GridColumn("summary_mapped_projects", "映射项目", G_SUMMARY_STATUS, editable=False, width=220,
               visible_modes={ViewMode.COST_SUMMARY}),
]


COLUMN_BY_KEY = {c.key: c for c in COLUMNS}
GROUP_BY_ID = {g.group_id: g for g in GROUPS}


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

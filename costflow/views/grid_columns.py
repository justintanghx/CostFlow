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

from collections.abc import MutableMapping, MutableSet, Sequence
from dataclasses import dataclass, field
from enum import Enum
from typing import Dict, List, Optional, Set, Tuple

from costflow.field_catalog import standard_field_key_for_grid_key
from costflow.services.i18n import t as _ui_t


class ViewMode(str, Enum):
    COST_SUMMARY = "cost_summary"  # 跨项目成本汇总视角
    COST_SUMMARY_DETAIL = "cost_summary_detail"
    PROJECT_INFO = "project_info"  # 项目信息表
    COST_CODE = "cost_code"  # 动态成本科目视角
    FLOW = "flow"  # 流程视角 (Phase 2.1) — flat single-group columns
    SUPPLIER = "supplier"  # 供应商视角
    METRICS = "metrics"  # 指标分析视角
    FEE_CATEGORY = "fee_category"  # 人工/材料/分包商/其他费用视角
    COST_CODE_DICT = "cost_code_dict"  # 科目释义可编辑字典视角
    PROJECT_BUDGET = "project_budget"  # 项目预算工作簿视角 (多标签, 独立 widget)
    CONTRACT_LEDGER = "contract_ledger"  # 合同台账 (动态成本大改造 M3, 替换旧 CONTRACT)
    PAYMENT = "payment"  # 付款视角 (按月时间轴表 + 柱线图, 大改造III C)
    COST_REPORT = "cost_report"  # 成本报告 (拍照对比 + 后评估, 大改造III D, 独立 widget)
    OFF_PROCESS_COST = "off_process_cost"  # 无流程成本 (手动录入没走流程的费用, 计入动态成本)


@dataclass
class GridRow:
    """Transport-neutral row payload shared by presenters and the Qt grid."""

    row_id: str
    record_id: int
    level: int
    is_group: bool = False
    background: str | None = None
    cells: MutableMapping[str, str] = field(default_factory=dict)
    raw_cells: MutableMapping[str, object] = field(default_factory=dict)
    semantic_edit_values: dict[str, object] = field(default_factory=dict)
    editable_override: MutableSet[str] = field(default_factory=set)
    readonly_override: MutableSet[str] = field(default_factory=set)
    cell_backgrounds: dict[str, str] = field(default_factory=dict)
    cell_fg: dict[str, str] = field(default_factory=dict)
    cell_bold: set[str] = field(default_factory=set)
    tooltips: dict[str, object] = field(default_factory=dict)
    merge_group: str | None = None
    shared_columns: set[str] = field(default_factory=set)
    span_overrides: dict[str, str] = field(default_factory=dict)
    cost_code_level: int = 0
    default_collapsed: bool = False
    source_key: str = ""
    record_key: str = ""
    source_row_id: str = ""
    parent_row_key: str = ""
    footer_own: dict[str, object] = field(default_factory=dict)

    def __deepcopy__(self, memo):
        """Isolate mutable display state while retaining immutable row metadata."""
        from copy import deepcopy

        result = object.__new__(type(self))
        memo[id(self)] = result
        for key, value in self.__dict__.items():
            kind = type(value)
            if kind in (str, int, float, bool, type(None)):
                copied = value
            elif kind in (dict, list, set) and not value:
                # Empty builtins have no descendants to traverse. Keep memo
                # identity so aliased style containers remain aliased privately.
                identity = id(value)
                if identity not in memo:
                    memo[identity] = kind()
                copied = memo[identity]
            else:
                copied = deepcopy(value, memo)
            result.__dict__[key] = copied
        return result


class FlowGridRow(GridRow):
    """Materialize empty, row-private styling containers on first access."""

    _private_defaults = {
        "cell_backgrounds": dict, "cell_fg": dict, "cell_bold": set, "tooltips": dict,
        "shared_columns": set, "span_overrides": dict, "semantic_edit_values": dict,
    }

    def discard_unused_styles(self):
        # Called only for freshly constructed, internally owned cloud rows.
        # Subsequent assignments preserve the caller's exact container.
        data = vars(self)
        for name, factory in self._private_defaults.items():
            value = data.get(name)
            if type(value) is factory and not value:
                del data[name]

    def __getattr__(self, name):
        factory = self._private_defaults.get(name)
        if factory is None:
            raise AttributeError(name)
        value = factory()
        setattr(self, name, value)
        return value


# Group ids
G_COST_CODE = "cost_code_band"  # 科目代码栏  (cost_code view only)
G_BUDGET = "budget_band"  # 预算栏       (cost_code view only)
G_SUBJECT_DYNAMIC = "subject_dynamic_band"  # 动态成本汇总栏 (cost_code view only)

# 科目视角重做 A(2026-06-12, owner 批准): 顶部 5 大类合并表头。**仅 COST_CODE 视角**把列
# remap 到这 5 个 super-group 并按大类重排(见 COST_CODE_LAYOUT + visible_columns); GroupedHeader
# 自然合并成 5 条大类 band, 每类各自独立 +/- 折叠。其它视角的列/分组完全不变(隔离风险, 不搞坏
# 流程/合同台账/供应商等)。owner 2026-06-12 第二轮拍板的 5 分类(合同范围/金额归动态成本, 付款
# 比例/剩余自成「付款信息」, 流程明细各列归「流程信息」)。
G_CC_SUBJECT = "cc_subject_band"  # 成本科目(Cost Code / 科目中文描述)
G_CC_BUDGET = "cc_budget_band"  # 预算(预算清单项…预算备注 共 7 列)
G_CC_DYNAMIC = "cc_dynamic_band"  # 动态成本(动态/已发生/待发生/待发生备注 + 合同范围/合同金额)
G_CC_PAYMENT = "cc_payment_band"  # 付款信息(累计已付款/比例 + 剩余未付款/比例 + 是否超付)
G_CC_FLOW = "cc_flow_band"  # 流程信息(归属合同/识别码 + 流程明细各列 + 下载信息)
G_PLAN = "plan_band"  # 合约规划栏   (项目 8 — 新)
G_CONTRACT = "contract_band"  # 合同栏
G_DYN_CODE = "dyn_code_band"  # 动态成本     (项目 8 — 新单列组)
G_PAYMENT = "payment_band"  # 付款信息栏
G_DOWNLOAD = "download_band"  # 下载信息栏
G_ANALYSIS = "analysis_band"  # 供应商 / 指标分析栏
G_SUPPLIER = "supplier_analysis_band"  # 供应商项目横向栏
G_FEE = "fee_band"  # 费用类别栏
G_FEE_BUDGET = "fee_budget_band"  # 费用类别预算栏
G_FEE_CONTRACT = "fee_contract_band"  # 费用类别合同栏
G_FEE_DYNAMIC = "fee_dynamic_band"  # 稳定内部 ID；界面仅展示费用类别成本事实
G_SUMMARY_PROJECT = "summary_project_band"
G_SUMMARY_COST = "summary_cost_band"
G_SUMMARY_PAYMENT = "summary_payment_band"
G_SUMMARY_STATUS = "summary_status_band"
G_PROJECT_INFO_BASE = "project_info_base_band"
G_PROJECT_INFO_MAIN = "project_info_main_band"
G_PROJECT_INFO_ADU = "project_info_adu_band"
G_PROJECT_INFO_FORMULA = "project_info_formula_band"
G_PROJECT_INFO_SUMMARY = "project_info_summary_band"  # 面积求和(建筑面积/生活面积), 置于明细前
G_PROJECT_INFO_FLAG = "project_info_flag_band"
G_COST_CODE_DICT = "cost_code_dict_band"  # 科目释义字典栏
G_LEDGER = "ledger_band"  # 合同台账栏 (动态成本大改造 M3)
G_OFF_PROCESS = "off_process_band"  # 无流程成本栏

# 兼容旧导入（部分 presenter 代码仍引用）。新代码全部走上面的 G_* 常量。
G_DYNAMIC = G_DYN_CODE


@dataclass
class GridGroup:
    group_id: str
    label: str
    visible_modes: Set[ViewMode] = field(
        default_factory=lambda: {ViewMode.COST_CODE}
    )
    parent_group: Optional[str] = None  # for nested headers (no longer used after 项目 8)
    # 项目 6 — 浅色商务配色：浅底 + 深字。
    bg: str = "#DCE7F7"
    fg: str = "#1A3A6C"
    # 大改造III item4(横向折叠收成「合计」列, owner 拍板 2026-06-12)：把该类别横向折叠时，
    # 不再「只留首列」，而是收成单独一列——只保留这一「代表金额列」(=该科目该类别的合计口径)
    # 并在表头第二行把它的列名改显「合计」，其余列隐藏；展开即恢复。None=该组无金额合计，
    # 折叠退回「保留首列」旧行为(科目代码/识别码等纯文本组)。代表列须是该组语义上的总额列，
    # 避免把单价/已发生/待发生等子项相加造成双计(财务铁律)。
    collapse_total_key: Optional[str] = None


@dataclass
class GridColumn:
    key: str  # internal column key
    label: str  # visible header
    group_id: str
    editable: bool = False
    width: int = 120
    align: str = "left"  # left / right / center
    visible_modes: Set[ViewMode] = field(
        default_factory=lambda: {ViewMode.COST_CODE}
    )
    dropdown: Optional[str] = None  # dropdown key — resolved by the dropdown provider
    multi_select: bool = False
    is_amount: bool = False
    is_percent: bool = False
    # 条7: 单价/比率类金额列——是金额但「相加无意义」, 固定合计行不对其求和(留空)。
    no_footer_sum: bool = False
    description: str = ""
    field_key: Optional[str] = None

    def visible_in(self, mode: ViewMode) -> bool:
        return mode in self.visible_modes

    def __post_init__(self) -> None:
        if self.field_key is None:
            self.field_key = standard_field_key_for_grid_key(self.key)


def column_title_for_language(key: str, default: str, language: str) -> str:
    """Return a system column title by canonical column identity.

    ``default`` is only a safe fallback for extension columns that do not yet
    have a registered presentation key. Business cell values never pass
    through this helper.
    """

    from costflow.services.i18n import t_for_language

    return t_for_language(f"grid.column.{key}", language, str(default))


def column_title(key: str, default: str) -> str:
    """Return a system column title in the current UI language."""

    from costflow.services.i18n import t

    return t(f"grid.column.{key}", str(default))


def group_title_for_language(group_id: str, default: str, language: str) -> str:
    """Return a system header-band title by canonical group identity."""

    from costflow.services.i18n import t_for_language

    return t_for_language(f"grid.group.{group_id}", language, str(default))


def group_title(group_id: str, default: str) -> str:
    """Return a system header-band title in the current UI language."""

    from costflow.services.i18n import t

    return t(f"grid.group.{group_id}", str(default))


# ---------------------------------------------------------------------------
# Group + column registry — 项目 8 列结构
# ---------------------------------------------------------------------------

GROUPS: List[GridGroup] = [
    GridGroup("cost_summary_detail", "成本汇总明细", visible_modes={ViewMode.COST_SUMMARY_DETAIL}),
    # ----- 科目视角专属（最左两栏）-----
    GridGroup(
        G_COST_CODE, "科目代码栏", visible_modes={ViewMode.COST_CODE}, bg="#E8ECEF", fg="#263238"
    ),
    GridGroup(
        G_BUDGET,
        "预算栏",
        visible_modes={ViewMode.COST_CODE},
        bg="#F1ECE3",
        fg="#5D4037",
        collapse_total_key="bg_amount",
    ),
    GridGroup(
        G_SUBJECT_DYNAMIC,
        "动态成本汇总栏",
        visible_modes={ViewMode.COST_CODE},
        bg="#E3EFE0",
        fg="#2E5331",
        collapse_total_key="subject_dynamic_cost",
    ),
    # ----- 科目视角重做 A: 顶部 5 大类合并表头(仅 COST_CODE; 上面三个旧 COST_CODE 组在本视角
    #       已不被引用, 列改挂到下面 5 个 super-group; 旧组定义保留仅兼容其它引用) -----
    GridGroup(
        G_CC_SUBJECT, "成本科目", visible_modes={ViewMode.COST_CODE}, bg="#ECEFF1", fg="#37474F"
    ),
    GridGroup(
        G_CC_BUDGET,
        "预算",
        visible_modes={ViewMode.COST_CODE},
        bg="#F1ECE3",
        fg="#5D4037",
        collapse_total_key="bg_amount",
    ),
    GridGroup(
        G_CC_DYNAMIC,
        "动态成本",
        visible_modes={ViewMode.COST_CODE},
        bg="#E3EFE0",
        fg="#2E5331",
        collapse_total_key="subject_dynamic_cost",
    ),
    GridGroup(
        G_CC_PAYMENT,
        "付款信息",
        visible_modes=set(),  # owner 2026-06-15「删掉」: 科目视角付款 5 列移除 → 该大类带退役
        bg="#E2F2EF",
        fg="#0F4C46",
        collapse_total_key="paid_total",
    ),
    GridGroup(
        G_CC_FLOW,
        "流程信息",
        visible_modes={ViewMode.COST_CODE},
        bg="#DCE7F7",
        fg="#1A3A6C",
        collapse_total_key="split_amount",
    ),
    # ----- 合约视角列序（cost_code 视角也复用这套）-----
    GridGroup(
        G_PLAN,
        "合约规划栏",
        visible_modes={ViewMode.COST_CODE},
        bg="#FFF4E0",
        fg="#7C5E2C",
    ),
    GridGroup(
        G_CONTRACT,
        "合同栏",
        visible_modes={ViewMode.COST_CODE},
        bg="#DCE7F7",
        fg="#1A3A6C",
    ),
    GridGroup(
        G_DYN_CODE,
        "动态成本",
        visible_modes={ViewMode.COST_CODE, ViewMode.FLOW},
        bg="#E3EFE0",
        fg="#2E5331",
    ),
    GridGroup(
        G_PAYMENT,
        "付款信息栏",
        visible_modes={ViewMode.COST_CODE, ViewMode.FLOW},
        bg="#E2F2EF",
        fg="#0F4C46",
        collapse_total_key="split_amount",
    ),
    GridGroup(
        G_DOWNLOAD,
        "下载信息栏",
        visible_modes={ViewMode.COST_CODE, ViewMode.FLOW, ViewMode.SUPPLIER},
        bg="#EEE6F4",
        fg="#4A1F70",
    ),
    GridGroup(G_ANALYSIS, "指标分析", visible_modes={ViewMode.METRICS}, bg="#E8F0FE", fg="#174EA6"),
    GridGroup(
        G_SUPPLIER, "供应商项目横向", visible_modes={ViewMode.SUPPLIER}, bg="#E8F0FE", fg="#174EA6"
    ),
    GridGroup(G_FEE, "费用类别", visible_modes={ViewMode.FEE_CATEGORY}, bg="#E8ECEF", fg="#263238"),
    GridGroup(
        G_FEE_BUDGET,
        "预算栏",
        visible_modes={ViewMode.FEE_CATEGORY},
        bg="#F1ECE3",
        fg="#5D4037",
        collapse_total_key="fee_budget_amount",
    ),
    GridGroup(
        G_FEE_CONTRACT, "合同栏", visible_modes={ViewMode.FEE_CATEGORY}, bg="#DCE7F7", fg="#1A3A6C"
    ),
    GridGroup(
        G_FEE_DYNAMIC,
        "成本栏",
        visible_modes={ViewMode.FEE_CATEGORY},
        bg="#E3EFE0",
        fg="#2E5331",
        collapse_total_key="fee_incurred_dynamic_cost",
    ),
    GridGroup(
        G_SUMMARY_PROJECT,
        "项目信息",
        visible_modes={ViewMode.COST_SUMMARY},
        bg="#E8ECEF",
        fg="#263238",
    ),
    GridGroup(
        G_SUMMARY_COST,
        "成本汇总",
        visible_modes={ViewMode.COST_SUMMARY},
        bg="#E3EFE0",
        fg="#2E5331",
        collapse_total_key="summary_dynamic_cost",
    ),
    GridGroup(
        G_SUMMARY_PAYMENT,
        "付款情况",
        visible_modes={ViewMode.COST_SUMMARY},
        bg="#E2F2EF",
        fg="#0F4C46",
        collapse_total_key="summary_paid_amount",
    ),
    GridGroup(
        G_SUMMARY_STATUS,
        "映射/超支",
        visible_modes={ViewMode.COST_SUMMARY},
        bg="#FBEEE2",
        fg="#8A4A1A",
    ),
    GridGroup(
        G_PROJECT_INFO_BASE,
        "项目基础信息",
        visible_modes={ViewMode.PROJECT_INFO},
        bg="#E8ECEF",
        fg="#263238",
    ),
    GridGroup(
        G_PROJECT_INFO_MAIN,
        "主屋面积录入",
        visible_modes={ViewMode.PROJECT_INFO},
        bg="#E3EFE0",
        fg="#2E5331",
    ),
    GridGroup(
        G_PROJECT_INFO_ADU,
        "ADU 面积录入",
        visible_modes={ViewMode.PROJECT_INFO},
        bg="#E2F2EF",
        fg="#0F4C46",
    ),
    GridGroup(
        G_PROJECT_INFO_SUMMARY,
        "面积求和",
        visible_modes={ViewMode.PROJECT_INFO},
        bg="#FDEBD0",
        fg="#7C4A12",
    ),
    GridGroup(
        G_PROJECT_INFO_FORMULA,
        "面积公式",
        visible_modes={ViewMode.PROJECT_INFO},
        bg="#FFF4E0",
        fg="#7C5E2C",
    ),
    GridGroup(
        G_PROJECT_INFO_FLAG,
        "子行标记",
        visible_modes={ViewMode.PROJECT_INFO},
        bg="#F1ECE3",
        fg="#5D4037",
    ),
    GridGroup(
        G_COST_CODE_DICT,
        "科目释义",
        visible_modes={ViewMode.COST_CODE_DICT},
        bg="#E8ECEF",
        fg="#263238",
    ),
    GridGroup(
        G_LEDGER, "合同台账", visible_modes={ViewMode.CONTRACT_LEDGER}, bg="#DCE7F7", fg="#1A3A6C"
    ),
    GridGroup(
        G_OFF_PROCESS,
        "无流程成本",
        visible_modes={ViewMode.OFF_PROCESS_COST},
        bg="#F3E8F7",
        fg="#5B2A86",
    ),
]


COLUMNS: List[GridColumn] = [
    # ----- 科目代码栏 (cost_code view only) -----
    # 动态成本大改造 M6/需求3: Cost Code 与 Code Description 合并成一列——cc_code 单元格直接显示
    # "科目释义Cost Code␠Description"(加宽), cc_desc 列隐藏(visible_modes 清空)。中文描述列保留。
    GridColumn(
        "cc_code",
        "Cost Code",
        G_COST_CODE,
        editable=False,
        width=260,
        visible_modes={ViewMode.COST_CODE},
    ),
    GridColumn(
        "cc_desc", "Code Description", G_COST_CODE, editable=False, width=180, visible_modes=set()
    ),
    GridColumn(
        "cc_desc_zh",
        "科目中文描述",
        G_COST_CODE,
        editable=False,
        width=150,
        visible_modes={ViewMode.COST_CODE},
    ),
    # ----- 预算栏 (cost_code view only) -----
    GridColumn(
        "bg_item",
        "预算清单项",
        G_BUDGET,
        editable=True,
        width=150,
        visible_modes={ViewMode.COST_CODE},
    ),
    GridColumn(
        "bg_desc",
        "清单说明",
        G_BUDGET,
        editable=True,
        width=180,
        visible_modes={ViewMode.COST_CODE},
    ),
    GridColumn(
        "bg_qty",
        "工程量",
        G_BUDGET,
        editable=True,
        align="right",
        width=80,
        visible_modes={ViewMode.COST_CODE},
    ),
    GridColumn(
        "bg_unit",
        "单位",
        G_BUDGET,
        editable=True,
        width=70,
        visible_modes={ViewMode.COST_CODE},
        dropdown="units",
    ),
    GridColumn(
        "bg_price",
        "单价",
        G_BUDGET,
        editable=True,
        align="right",
        width=90,
        visible_modes={ViewMode.COST_CODE},
        is_amount=True,
        no_footer_sum=True,  # 条7: 预算单价相加无意义, 合计行不求和
    ),
    GridColumn(
        "bg_amount",
        "预算金额",
        G_BUDGET,
        editable=True,
        align="right",
        width=110,
        visible_modes={ViewMode.COST_CODE},
        is_amount=True,
    ),
    GridColumn(
        "bg_remark",
        "预算备注",
        G_BUDGET,
        editable=True,
        width=160,
        visible_modes={ViewMode.COST_CODE},
    ),
    # ----- 动态成本汇总栏 (cost_code view only) -----
    # 4 列从原 G_BUDGET 中迁出：这几列在语义上属于动态成本，不再随预算栏一起折叠/隐藏。
    GridColumn(
        "subject_dynamic_cost",
        "动态成本",
        G_SUBJECT_DYNAMIC,
        editable=False,
        align="right",
        width=120,
        visible_modes={ViewMode.COST_CODE},
        is_amount=True,
    ),
    # 默认自动计算；单项目标准科目头由云端行级权限开放明确的人工覆盖。
    GridColumn(
        "subject_incurred_dynamic_cost",
        "已发生成本",
        G_SUBJECT_DYNAMIC,
        editable=False,
        align="right",
        width=140,
        visible_modes={ViewMode.COST_CODE},
        is_amount=True,
    ),
    # 待发生只在 L1/L2/L3 科目头开放；presenter 通过行级 editable_override 精确放行。
    GridColumn(
        "subject_unincurred_dynamic_cost",
        "待发生成本",
        G_SUBJECT_DYNAMIC,
        editable=False,
        align="right",
        width=140,
        visible_modes={ViewMode.COST_CODE},
        is_amount=True,
    ),
    GridColumn(
        "subject_unincurred_remark",
        "待发生成本备注",
        G_SUBJECT_DYNAMIC,
        editable=True,
        width=180,
        visible_modes={ViewMode.COST_CODE},
    ),
    # 每一级科目按本级动态成本减预算计算净超支，正数显示，否则空白。
    # 父级不累计子级超支列；不同子科目的超支与结余在父级净额中相抵。
    GridColumn(
        "subject_budget_overrun",
        "预算超支",
        G_SUBJECT_DYNAMIC,
        editable=False,
        align="right",
        width=120,
        visible_modes={ViewMode.COST_CODE},
        is_amount=True,
    ),
    # 每一级科目按本级预算减动态成本计算净结余，正数显示，否则空白。
    # 与本级预算超支互斥，不能通过累加子级结余列得出。
    GridColumn(
        "subject_budget_surplus",
        "预算结余",
        G_SUBJECT_DYNAMIC,
        editable=False,
        align="right",
        width=120,
        visible_modes={ViewMode.COST_CODE},
        is_amount=True,
    ),
    # 合同范围 (动态成本大改造 II, R1 改名自「合同名称」/R6: 动态成本右侧, 该 Cost Code
    # 涉及的合同范围按序 | 拼接; M4 在其右侧加「合同金额」列 subject_contract_amount)。
    # 合同范围 (Task#45 owner 2026-06-13): 每合同紧凑 2 行 —— 第1行 合同范围+合同金额(合同总额),
    # 第2行 供应商+承包方式(来源=合同台账该合同)。加宽以容下「供应商 名称 + 承包方式」一行。
    GridColumn(
        "subject_contract_names",
        "合同范围",
        G_SUBJECT_DYNAMIC,
        editable=False,
        width=340,
        visible_modes={ViewMode.COST_CODE},
    ),
    # 合同金额 (R6/Task #45): 小计行显该码合计; 流程行按合同合并显「拆分合同额 X / 已付 Y」两个数
    # (拆分合同额来源=合同台账该合同在本码的拆分额, owner 2026-06-13)。加宽至能容下两段金额+标签。
    GridColumn(
        "subject_contract_amount",
        "合同金额(拆分合同额/已付)",
        G_SUBJECT_DYNAMIC,
        editable=False,
        align="right",
        width=290,
        is_amount=True,
        visible_modes={ViewMode.COST_CODE},
    ),
    # ----- 合约规划栏 (项目 8 — 新增) -----
    # 动态成本大改造 D1: 「合约规划」整套 owner 明确不要了 → visible_modes 清空, 任何视角不再出现
    # (旧 CONTRACT 合约视角已退役)。列定义保留仅为兼容引用, 不再渲染。
    GridColumn(
        "contract_planned_no", "合约规划编号", G_PLAN, editable=True, width=130, visible_modes=set()
    ),
    GridColumn(
        "contract_planned_name",
        "合约规划名称",
        G_PLAN,
        editable=True,
        width=160,
        visible_modes=set(),
    ),
    GridColumn(
        "contract_planned",
        "合约规划金额",
        G_PLAN,
        editable=True,
        align="right",
        width=130,
        is_amount=True,
        visible_modes=set(),
    ),
    GridColumn(
        "incurred_dynamic_cost",
        "已发生成本",
        G_PLAN,
        editable=False,
        align="right",
        width=140,
        is_amount=True,
        visible_modes=set(),
    ),
    # ----- 合同栏 (旧 CONTRACT 合约视角, 已被「合同台账」CONTRACT_LEDGER 替代) -----
    # 动态成本大改造 D1/owner 清理: 旧合约视角整套退役。这些列原 visible_modes 含 COST_CODE,
    # 会在科目视角的列菜单里残留并与新「合同名称」(subject_contract_names) 重复 ——
    # 全部 visible_modes=set() 彻底摘除(列定义保留仅兼容旧引用, 任何视角不再渲染), 与上面
    # 「合约规划」G_PLAN 的退役一致。新合同数据走「合同台账」led_* 列。
    GridColumn(
        "contract_name", "合同名称", G_CONTRACT, editable=True, width=160, visible_modes=set()
    ),
    GridColumn(
        "contract_total",
        "合同金额合计",
        G_CONTRACT,
        editable=False,
        align="right",
        width=130,
        is_amount=True,
        visible_modes=set(),
    ),
    GridColumn(
        "contract_amount",
        "主合同/变更合同金额",
        G_CONTRACT,
        editable=True,
        align="right",
        width=170,
        is_amount=True,
        visible_modes=set(),
    ),
    GridColumn(
        "contract_split_subject",
        "合同拆分科目",
        G_CONTRACT,
        editable=True,
        width=180,
        dropdown="cost_codes",
        visible_modes=set(),
    ),
    GridColumn(
        "contract_split_amount",
        "合同金额拆分",
        G_CONTRACT,
        editable=True,
        align="right",
        width=130,
        is_amount=True,
        visible_modes=set(),
    ),
    GridColumn(
        "contract_kind",
        "主合同/变更合同",
        G_CONTRACT,
        editable=True,
        width=130,
        dropdown="contract_kind",
        visible_modes=set(),
    ),
    GridColumn(
        "contract_standalone",
        "变更单独执行",
        G_CONTRACT,
        editable=True,
        width=110,
        dropdown="yes_no",
        visible_modes=set(),
    ),
    # ----- 供应商视角首列 -----
    GridColumn(
        "vendor_id",
        "Vendor ID",
        G_PAYMENT,
        editable=False,
        width=110,
        visible_modes={ViewMode.SUPPLIER},
    ),
    GridColumn(
        "supplier_name",
        "供应商名称",
        G_PAYMENT,
        editable=False,
        width=180,
        visible_modes={ViewMode.SUPPLIER},
    ),
    # 承包范围 (R3): 收款单位右侧, 存供应商主数据(cloud_vendor_master.scope_of_work), 可手改/可导入。
    GridColumn(
        "vendor_scope_of_work",
        "承包范围",
        G_PAYMENT,
        editable=True,
        width=220,
        visible_modes={ViewMode.SUPPLIER},
    ),
    GridColumn(
        "vendor_scope_cost_codes",
        "承包范围对应科目代码",
        G_PAYMENT,
        editable=True,
        width=240,
        visible_modes={ViewMode.SUPPLIER},
    ),
    # ----- 动态成本Cost Code (项目 8 — 单列组，所有视角都显示) -----
    # 归属合同 (动态成本大改造 M5/需求6): 流程Cost Code 左边, 软件按 项目+供应商+识别码 自动匹配的
    # 归属合同名; 多候选无法唯一判定→空+黄, 可手动从下拉选(写回 cloud_contract_row_overrides)。
    GridColumn(
        "attributed_contract",
        "归属合同",
        G_DYN_CODE,
        editable=True,
        width=180,
        dropdown="contracts",
        visible_modes={ViewMode.FLOW, ViewMode.COST_CODE},
    ),
    GridColumn(
        "sw_cost_code",
        "流程Cost Code",
        G_DYN_CODE,
        editable=False,
        width=220,
        dropdown="cost_codes",
        multi_select=True,
        visible_modes={ViewMode.COST_CODE, ViewMode.FLOW},
    ),
    # 动态成本大改造 M1 — 识别Cost Code: 按「科目释义」字典识别每条流程的真实科目,
    # 显示 "code␠Description"。后续(M2)所有汇总/索引改用本列。可编辑(单选重贴/多选拆行),
    # 下拉与「流程Cost Code」同一套(选项=科目释义 code␠desc)。
    GridColumn(
        "recognized_cost_code",
        "识别Cost Code",
        G_DYN_CODE,
        editable=True,
        width=220,
        dropdown="cost_codes",
        multi_select=True,
        visible_modes={ViewMode.COST_CODE, ViewMode.FLOW},
    ),
    # ----- 付款信息栏 (Phase 2.1 — all visible in FLOW mode too) -----
    GridColumn(
        "flow_detail",
        "流程详情",
        G_PAYMENT,
        editable=False,
        width=260,
        visible_modes={ViewMode.COST_CODE, ViewMode.FLOW, ViewMode.SUPPLIER},
    ),
    GridColumn(
        "flow_amount",
        "流程金额",
        G_PAYMENT,
        editable=False,
        align="right",
        width=110,
        is_amount=True,
        visible_modes={ViewMode.COST_CODE, ViewMode.FLOW, ViewMode.SUPPLIER},
    ),
    GridColumn(
        "split_amount",
        "识别拆分金额",
        G_PAYMENT,
        editable=True,
        align="right",
        width=110,
        is_amount=True,
        visible_modes={ViewMode.COST_CODE, ViewMode.FLOW, ViewMode.SUPPLIER},
    ),
    # owner 2026-06-07: 每条流程「是否计入动态」(默认按类型+状态算, 可逐行改, 状态变自动跟随)。
    # 成本汇总/供应商视角的金额求和只统计「是」的取数叶子。三个流程级视角联动。
    GridColumn(
        "include_in_dynamic",
        "是否计入动态",
        G_PAYMENT,
        editable=True,
        align="center",
        width=110,
        dropdown="yes_no",
        visible_modes={ViewMode.COST_CODE, ViewMode.FLOW},
    ),
    GridColumn(
        "payer",
        "流程付款单位",
        G_PAYMENT,
        editable=False,
        width=140,
        visible_modes={ViewMode.COST_CODE, ViewMode.FLOW, ViewMode.SUPPLIER},
    ),
    GridColumn(
        "payee",
        "流程收款单位",
        G_PAYMENT,
        editable=False,
        width=140,
        visible_modes={ViewMode.COST_CODE, ViewMode.FLOW, ViewMode.SUPPLIER},
    ),
    # 识别供应商名称紧跟流程收款单位，便于核对源值与供应商名单。
    GridColumn(
        "recognized_vendor_name",
        "识别供应商名称",
        G_PAYMENT,
        editable=True,
        width=160,
        dropdown="vendors",
        visible_modes={ViewMode.COST_CODE, ViewMode.FLOW, ViewMode.SUPPLIER},
    ),
    GridColumn(
        "project_name",
        "流程项目名称",
        G_PAYMENT,
        editable=False,
        width=200,
        dropdown="projects",
        visible_modes={ViewMode.COST_CODE, ViewMode.FLOW, ViewMode.SUPPLIER},
    ),
    # 识别项目名称紧跟流程项目名称；多义/识别不出标黄待确认 (可双击改 — 见 editing)。
    GridColumn(
        "recognized_project_name",
        "识别项目名称",
        G_PAYMENT,
        editable=True,
        width=180,
        dropdown="projects",
        visible_modes={ViewMode.COST_CODE, ViewMode.FLOW, ViewMode.SUPPLIER},
    ),
    GridColumn(
        "flow_type",
        "流程类型",
        G_PAYMENT,
        editable=False,
        width=120,
        visible_modes={ViewMode.COST_CODE, ViewMode.FLOW, ViewMode.SUPPLIER},
    ),
    GridColumn(
        "request_no",
        "流程编号或时间",
        G_PAYMENT,
        editable=False,
        width=170,
        visible_modes={ViewMode.COST_CODE, ViewMode.FLOW, ViewMode.SUPPLIER},
    ),
    GridColumn(
        "flow_ledger_comparison",
        "流程与流水比对",
        G_PAYMENT,
        editable=False,
        width=360,
        visible_modes={ViewMode.COST_CODE},
    ),
    GridColumn(
        "flow_url",
        "流程链接",
        G_PAYMENT,
        editable=False,
        width=280,
        visible_modes={ViewMode.COST_CODE, ViewMode.FLOW},
    ),
    GridColumn(
        "flow_status",
        "流程状态",
        G_PAYMENT,
        editable=False,
        width=110,
        visible_modes={ViewMode.COST_CODE, ViewMode.FLOW, ViewMode.SUPPLIER},
    ),
    GridColumn(
        "attachment",
        "流程附件及数量",
        G_PAYMENT,
        editable=False,
        width=130,
        visible_modes={ViewMode.COST_CODE, ViewMode.FLOW, ViewMode.SUPPLIER},
    ),
    GridColumn(
        "split_row_type",
        "流程拆分行",
        G_PAYMENT,
        editable=False,
        width=100,
        visible_modes={ViewMode.COST_CODE, ViewMode.FLOW, ViewMode.SUPPLIER},
    ),
    GridColumn(
        "split_basis",
        "拆分金额依据",
        G_PAYMENT,
        editable=False,
        width=130,
        visible_modes={ViewMode.COST_CODE, ViewMode.FLOW, ViewMode.SUPPLIER},
    ),
    GridColumn(
        "remark",
        "备注",
        G_PAYMENT,
        editable=True,
        width=200,
        visible_modes={ViewMode.COST_CODE, ViewMode.FLOW, ViewMode.SUPPLIER},
    ),
    GridColumn(
        "adjustment_log",
        "调整记录",
        G_PAYMENT,
        editable=False,
        width=260,
        visible_modes={ViewMode.COST_CODE, ViewMode.FLOW, ViewMode.SUPPLIER},
    ),
    # owner 2026-06-24: 已退役「合约视角」(ViewMode.CONTRACT)及其专属付款进度 5 列(累计已付款/比例 +
    # 剩余未付款/比例 + 是否超付)整体删除——合同付款进度改由「合同台账」(CONTRACT_LEDGER)承载。
    # ----- 下载信息栏 (also FLOW) -----
    GridColumn(
        "download_info",
        "流程下载信息",
        G_DOWNLOAD,
        editable=False,
        width=160,
        visible_modes={ViewMode.COST_CODE, ViewMode.FLOW, ViewMode.SUPPLIER},
    ),
    GridColumn(
        "supplier_projects",
        "项目横向",
        G_SUPPLIER,
        editable=False,
        width=260,
        visible_modes={ViewMode.SUPPLIER},
    ),
    GridColumn(
        "supplier_project_flow_counts",
        "各项目流程数",
        G_SUPPLIER,
        editable=False,
        align="right",
        width=130,
        visible_modes={ViewMode.SUPPLIER},
    ),
    GridColumn(
        "supplier_project_amounts",
        "各项目流程金额",
        G_SUPPLIER,
        editable=False,
        align="right",
        width=180,
        visible_modes={ViewMode.SUPPLIER},
    ),
    GridColumn(
        "supplier_project_split_amounts",
        "各项目拆分金额",
        G_SUPPLIER,
        editable=False,
        align="right",
        width=180,
        visible_modes={ViewMode.SUPPLIER},
    ),
    # ----- 供应商 / 指标分析 -----
    GridColumn(
        "supplier_flow_count",
        "流程数量",
        G_SUPPLIER,
        editable=False,
        align="right",
        width=90,
        visible_modes={ViewMode.SUPPLIER},
    ),
    GridColumn(
        "metric_project", "项目", G_ANALYSIS, editable=False, width=180, visible_modes=set()
    ),
    GridColumn(
        "metric_cc_code",
        "Cost Code",
        G_ANALYSIS,
        editable=False,
        width=110,
        visible_modes={ViewMode.METRICS},
    ),
    GridColumn(
        "metric_cc_desc",
        "Code Description",
        G_ANALYSIS,
        editable=False,
        width=190,
        visible_modes={ViewMode.METRICS},
    ),
    GridColumn(
        "metric_cc_desc_zh",
        "科目中文描述",
        G_ANALYSIS,
        editable=False,
        width=160,
        visible_modes={ViewMode.METRICS},
    ),
    GridColumn(
        "metric_qty",
        "指标工程量",
        G_ANALYSIS,
        editable=True,
        align="right",
        width=110,
        visible_modes={ViewMode.METRICS},
    ),
    GridColumn(
        "metric_unit",
        "指标单位",
        G_ANALYSIS,
        editable=True,
        width=90,
        visible_modes={ViewMode.METRICS},
        dropdown="units",
    ),
    GridColumn(
        "metric_area_type",
        "面积类型",
        G_ANALYSIS,
        editable=True,
        width=160,
        visible_modes={ViewMode.METRICS},
        dropdown="area_types",
    ),
    GridColumn(
        "metric_area",
        "面积",
        G_ANALYSIS,
        editable=True,
        align="right",
        width=110,
        visible_modes={ViewMode.METRICS},
    ),
    GridColumn(
        "metric_budget_amount",
        "预算金额",
        G_ANALYSIS,
        editable=False,
        align="right",
        width=120,
        visible_modes={ViewMode.METRICS},
        is_amount=True,
    ),
    GridColumn(
        "budget_unit_metric",
        "预算单价指标",
        G_ANALYSIS,
        editable=False,
        align="right",
        width=120,
        visible_modes={ViewMode.METRICS},
    ),
    GridColumn(
        "metric_dynamic_cost",
        "动态成本",
        G_ANALYSIS,
        editable=False,
        align="right",
        width=120,
        visible_modes={ViewMode.METRICS},
        is_amount=True,
    ),
    GridColumn(
        "dynamic_unit_metric",
        "动态成本单价指标",
        G_ANALYSIS,
        editable=False,
        align="right",
        width=150,
        visible_modes={ViewMode.METRICS},
    ),
    GridColumn(
        "budget_area_metric",
        "预算单方指标",
        G_ANALYSIS,
        editable=False,
        align="right",
        width=120,
        visible_modes={ViewMode.METRICS},
    ),
    GridColumn(
        "dynamic_area_metric",
        "动态成本单方指标",
        G_ANALYSIS,
        editable=False,
        align="right",
        width=150,
        visible_modes={ViewMode.METRICS},
    ),
    # ----- 人工 / 材料 / 分包商 / 其他费用视角 -----
    GridColumn(
        "fee_category",
        "人工/材料/分包类别",
        G_FEE,
        editable=False,
        width=170,
        visible_modes={ViewMode.FEE_CATEGORY},
    ),
    # R8: Cost Code + Code Description 合并成一列(显示 "code␠desc", 同科目 cc_code); fee_cc_desc 退役。
    GridColumn(
        "fee_cc_code",
        "Cost Code",
        G_FEE,
        editable=False,
        width=240,
        visible_modes={ViewMode.FEE_CATEGORY},
    ),
    GridColumn(
        "fee_cc_desc", "Code Description", G_FEE, editable=False, width=190, visible_modes=set()
    ),
    GridColumn(
        "fee_cc_desc_zh",
        "科目中文描述",
        G_FEE,
        editable=False,
        width=160,
        visible_modes={ViewMode.FEE_CATEGORY},
    ),
    GridColumn(
        "fee_budget_amount",
        "预算金额",
        G_FEE_BUDGET,
        editable=False,
        align="right",
        width=130,
        visible_modes={ViewMode.FEE_CATEGORY},
        is_amount=True,
    ),
    # 费用类别只保留可直接归类的预算/已发生。待发生及其派生列无权威
    # 的费用类别分配依据，列保留但置空，也不进入 footer 求和。
    GridColumn(
        "fee_contract_amount",
        "合同金额",
        G_FEE_CONTRACT,
        editable=False,
        align="right",
        width=130,
        visible_modes=set(),
        is_amount=True,
    ),
    GridColumn(
        "fee_incurred_dynamic_cost",
        "已发生成本",
        G_FEE_DYNAMIC,
        editable=False,
        align="right",
        width=140,
        visible_modes={ViewMode.FEE_CATEGORY},
        is_amount=True,
    ),
    GridColumn(
        "fee_unincurred_dynamic_cost",
        "待发生成本",
        G_FEE_DYNAMIC,
        editable=False,
        align="right",
        width=140,
        visible_modes={ViewMode.FEE_CATEGORY},
        is_amount=True,
        no_footer_sum=True,
    ),
    GridColumn(
        "fee_dynamic_cost",
        "动态成本",
        G_FEE_DYNAMIC,
        editable=False,
        align="right",
        width=130,
        visible_modes={ViewMode.FEE_CATEGORY},
        is_amount=True,
        no_footer_sum=True,
    ),
    # 费用类别无待发生分配，因此也无可审计的类别超支/结余。
    GridColumn(
        "fee_budget_overrun",
        "预算超支",
        G_FEE_DYNAMIC,
        editable=False,
        align="right",
        width=120,
        visible_modes={ViewMode.FEE_CATEGORY},
        is_amount=True,
        no_footer_sum=True,
    ),
    GridColumn(
        "fee_budget_surplus",
        "预算结余",
        G_FEE_DYNAMIC,
        editable=False,
        align="right",
        width=120,
        visible_modes={ViewMode.FEE_CATEGORY},
        is_amount=True,
        no_footer_sum=True,
    ),
    GridColumn(
        "fee_notes",
        "口径说明",
        G_FEE_DYNAMIC,
        editable=False,
        width=260,
        visible_modes={ViewMode.FEE_CATEGORY},
    ),
    # ----- 项目信息表 -----
    GridColumn(
        "project_info_project_id",
        "项目编号",
        G_PROJECT_INFO_BASE,
        editable=False,
        width=110,
        visible_modes={ViewMode.PROJECT_INFO},
        field_key="project_number",
    ),
    GridColumn(
        "project_info_project_name",
        "项目名称",
        G_PROJECT_INFO_BASE,
        editable=False,
        width=220,
        visible_modes={ViewMode.PROJECT_INFO},
        field_key="project_name",
    ),
    GridColumn(
        "project_info_project_type",
        "项目类型",
        G_PROJECT_INFO_BASE,
        editable=False,
        width=110,
        visible_modes={ViewMode.PROJECT_INFO},
        field_key="project_type",
    ),
    GridColumn(
        "project_info_cost_owner",
        "成本经办人",
        G_PROJECT_INFO_BASE,
        editable=False,
        width=120,
        visible_modes={ViewMode.PROJECT_INFO},
        field_key="cost_owner",
    ),
    GridColumn(
        "project_info_latest_progress",
        "最新进度",
        G_PROJECT_INFO_BASE,
        editable=False,
        width=120,
        visible_modes={ViewMode.PROJECT_INFO},
        field_key="latest_progress",
    ),
    GridColumn(
        "project_info_area_type",
        "面积类型",
        G_PROJECT_INFO_BASE,
        editable=False,
        width=110,
        visible_modes={ViewMode.PROJECT_INFO},
        dropdown="project_area_types",
        field_key="project_area_type",
    ),
    GridColumn(
        "project_info_house_type",
        "户型",
        G_PROJECT_INFO_BASE,
        editable=False,
        width=110,
        visible_modes={ViewMode.PROJECT_INFO},
        field_key="house_type",
    ),
    GridColumn(
        "project_info_floor_count",
        "楼层数",
        G_PROJECT_INFO_BASE,
        editable=False,
        align="right",
        width=90,
        visible_modes={ViewMode.PROJECT_INFO},
        field_key="floor_count",
    ),
    GridColumn(
        "project_info_construction_type",
        "Construction Type",
        G_PROJECT_INFO_BASE,
        editable=False,
        width=130,
        visible_modes=set(),
        field_key="construction_type",
    ),
    GridColumn(
        "project_info_zone",
        "Zone",
        G_PROJECT_INFO_BASE,
        editable=False,
        width=100,
        visible_modes=set(),
        field_key="zone",
    ),
    GridColumn(
        "project_info_occupancy_group",
        "Occupancy Group",
        G_PROJECT_INFO_BASE,
        editable=False,
        width=130,
        visible_modes=set(),
        field_key="occupancy_group",
    ),
    GridColumn(
        "project_info_plot_area",
        "地块面积(Lot Size)",
        G_PROJECT_INFO_BASE,
        editable=False,
        align="right",
        width=140,
        visible_modes={ViewMode.PROJECT_INFO},
        field_key="plot_area",
    ),
    # owner R12/R14: 面积求和列移到明细前，先显建筑面积三列，再显生活面积求和。
    GridColumn(
        "project_info_building_area",
        "主屋+ADU建筑面积求和",
        G_PROJECT_INFO_SUMMARY,
        editable=False,
        align="right",
        width=150,
        visible_modes={ViewMode.PROJECT_INFO},
        field_key="building_area",
    ),
    GridColumn(
        "project_info_main_building_area",
        "主屋建筑面积求和",
        G_PROJECT_INFO_SUMMARY,
        editable=False,
        align="right",
        width=130,
        visible_modes={ViewMode.PROJECT_INFO},
        field_key="main_building_area",
    ),
    GridColumn(
        "project_info_adu_building_area",
        "ADU建筑面积求和",
        G_PROJECT_INFO_SUMMARY,
        editable=False,
        align="right",
        width=130,
        visible_modes={ViewMode.PROJECT_INFO},
        field_key="adu_building_area",
    ),
    GridColumn(
        "project_info_living_area",
        "生活面积求和",
        G_PROJECT_INFO_SUMMARY,
        editable=False,
        align="right",
        width=120,
        visible_modes={ViewMode.PROJECT_INFO},
        field_key="living_area",
    ),
    GridColumn(
        "project_info_main_living_area",
        "主屋 Living",
        G_PROJECT_INFO_MAIN,
        editable=False,
        align="right",
        width=110,
        visible_modes={ViewMode.PROJECT_INFO},
        field_key="main_living_area",
    ),
    GridColumn(
        "project_info_main_floor_1_area",
        "主屋 1F",
        G_PROJECT_INFO_MAIN,
        editable=False,
        align="right",
        width=100,
        visible_modes={ViewMode.PROJECT_INFO},
        field_key="main_floor_1_area",
    ),
    GridColumn(
        "project_info_main_floor_2_area",
        "主屋 2F",
        G_PROJECT_INFO_MAIN,
        editable=False,
        align="right",
        width=100,
        visible_modes={ViewMode.PROJECT_INFO},
        field_key="main_floor_2_area",
    ),
    GridColumn(
        "project_info_main_floor_3_area",
        "主屋 3F",
        G_PROJECT_INFO_MAIN,
        editable=False,
        align="right",
        width=100,
        visible_modes={ViewMode.PROJECT_INFO},
        field_key="main_floor_3_area",
    ),
    GridColumn(
        "project_info_main_garage_area",
        "主屋 Garage",
        G_PROJECT_INFO_MAIN,
        editable=False,
        align="right",
        width=110,
        visible_modes={ViewMode.PROJECT_INFO},
        field_key="main_garage_area",
    ),
    GridColumn(
        "project_info_main_porch_area",
        "主屋 Porch",
        G_PROJECT_INFO_MAIN,
        editable=False,
        align="right",
        width=110,
        visible_modes={ViewMode.PROJECT_INFO},
        field_key="main_porch_area",
    ),
    GridColumn(
        "project_info_main_balcony_deck_area",
        "主屋 Balcony/Deck",
        G_PROJECT_INFO_MAIN,
        editable=False,
        align="right",
        width=150,
        visible_modes={ViewMode.PROJECT_INFO},
        field_key="main_balcony_deck_area",
    ),
    GridColumn(
        "project_info_main_exterior_wall_area",
        "主屋外墙",
        G_PROJECT_INFO_MAIN,
        editable=False,
        align="right",
        width=110,
        visible_modes={ViewMode.PROJECT_INFO},
        field_key="main_exterior_wall_area",
    ),
    GridColumn(
        "project_info_main_roof_area",
        "主屋屋顶",
        G_PROJECT_INFO_MAIN,
        editable=False,
        align="right",
        width=110,
        visible_modes={ViewMode.PROJECT_INFO},
        field_key="main_roof_area",
    ),
    GridColumn(
        "project_info_adu_living_area",
        "ADU Living",
        G_PROJECT_INFO_ADU,
        editable=False,
        align="right",
        width=110,
        visible_modes={ViewMode.PROJECT_INFO},
        field_key="adu_living_area",
    ),
    GridColumn(
        "project_info_adu_garage_area",
        "ADU Garage",
        G_PROJECT_INFO_ADU,
        editable=False,
        align="right",
        width=110,
        visible_modes={ViewMode.PROJECT_INFO},
        field_key="adu_garage_area",
    ),
    GridColumn(
        "project_info_adu_porch_area",
        "ADU Porch",
        G_PROJECT_INFO_ADU,
        editable=False,
        align="right",
        width=110,
        visible_modes={ViewMode.PROJECT_INFO},
        field_key="adu_porch_area",
    ),
    GridColumn(
        "project_info_adu_balcony_deck_area",
        "ADU Balcony/Deck",
        G_PROJECT_INFO_ADU,
        editable=False,
        align="right",
        width=150,
        visible_modes={ViewMode.PROJECT_INFO},
        field_key="adu_balcony_deck_area",
    ),
    GridColumn(
        "project_info_adu_exterior_wall_area",
        "ADU 外墙面积",
        G_PROJECT_INFO_ADU,
        editable=False,
        align="right",
        width=120,
        visible_modes={ViewMode.PROJECT_INFO},
        field_key="adu_exterior_wall_area",
    ),
    GridColumn(
        "project_info_adu_roof_area",
        "ADU 屋面面积",
        G_PROJECT_INFO_ADU,
        editable=False,
        align="right",
        width=120,
        visible_modes={ViewMode.PROJECT_INFO},
        field_key="adu_roof_area",
    ),
    # 主屋+ADU/主屋/ADU 建筑面积求和与生活面积求和列已移到地块面积之后。
    GridColumn(
        "project_info_garage_area",
        "车库面积",
        G_PROJECT_INFO_SUMMARY,
        editable=False,
        align="right",
        width=120,
        visible_modes={ViewMode.PROJECT_INFO},
        field_key="garage_area",
    ),
    GridColumn(
        "project_info_porch_balcony_deck_area",
        "门廊/阳台/露台面积",
        G_PROJECT_INFO_SUMMARY,
        editable=False,
        align="right",
        width=160,
        visible_modes={ViewMode.PROJECT_INFO},
        field_key="porch_balcony_deck_area",
    ),
    GridColumn(
        "project_info_exterior_wall_area",
        "外墙面积",
        G_PROJECT_INFO_SUMMARY,
        editable=False,
        align="right",
        width=130,
        visible_modes={ViewMode.PROJECT_INFO},
        field_key="exterior_wall_area",
    ),
    GridColumn(
        "project_info_roof_area",
        "屋面面积",
        G_PROJECT_INFO_SUMMARY,
        editable=False,
        align="right",
        width=120,
        visible_modes={ViewMode.PROJECT_INFO},
        field_key="roof_area",
    ),
    # owner 2026-06-07: 末列「是否为子行」——填「子行」=该项目不参与识别/排列, 清空=顶层项目。
    GridColumn(
        "project_info_show_in_cost_summary",
        "是否展示",
        G_PROJECT_INFO_FLAG,
        editable=False,
        width=90,
        visible_modes={ViewMode.PROJECT_INFO},
        dropdown="yes_no",
        field_key="show_in_cost_summary",
    ),
    GridColumn(
        "project_info_is_sub_row",
        "是否为子行",
        G_PROJECT_INFO_FLAG,
        editable=False,
        width=120,
        visible_modes={ViewMode.PROJECT_INFO},
        dropdown="sub_row",
        field_key="is_sub_row",
    ),
    # ----- 科目释义可编辑字典视角 (科目释义 = cost code dictionary) -----
    GridColumn(
        "ccd_code",
        "Cost Code",
        G_COST_CODE_DICT,
        editable=True,
        width=120,
        visible_modes={ViewMode.COST_CODE_DICT},
    ),
    GridColumn(
        "ccd_desc",
        "Description",
        G_COST_CODE_DICT,
        editable=True,
        width=240,
        visible_modes={ViewMode.COST_CODE_DICT},
    ),
    GridColumn(
        "ccd_desc_zh",
        "中文描述",
        G_COST_CODE_DICT,
        editable=True,
        width=200,
        visible_modes={ViewMode.COST_CODE_DICT},
    ),
    GridColumn(
        "ccd_scope_en",
        "Explanation of Scope",
        G_COST_CODE_DICT,
        editable=True,
        width=320,
        visible_modes={ViewMode.COST_CODE_DICT},
    ),
    GridColumn(
        "ccd_scope_zh",
        "范围",
        G_COST_CODE_DICT,
        editable=True,
        width=320,
        visible_modes={ViewMode.COST_CODE_DICT},
    ),
    # ----- 合同台账视角 (动态成本大改造 II, R1: 两层嵌套 合同→项目→Cost Code) -----
    # 列序(owner锁定): 序号/项目名称(多选)/合同范围/供应商名称/承包方式/合同金额/
    #   报价·签订日期/合同拆分项目(跨其码行合并)/合同拆分Cost Code/对应金额/备注。
    # 头列(项目名称/合同范围/供应商/承包方式/金额/日期/备注)跨整份合同竖向合并;
    # 合同拆分项目 跨其项目的码行合并; 码/金额每行各自。led_scope DB 字段沿用 contract_name。
    GridColumn(
        "led_seq",
        "序号",
        G_LEDGER,
        editable=False,
        width=56,
        align="center",
        visible_modes={ViewMode.CONTRACT_LEDGER},
    ),
    GridColumn(
        "led_projects",
        "项目名称",
        G_LEDGER,
        editable=True,
        width=200,
        dropdown="projects",
        multi_select=True,
        visible_modes={ViewMode.CONTRACT_LEDGER},
    ),
    GridColumn(
        "led_scope",
        "合同范围",
        G_LEDGER,
        editable=True,
        width=220,
        visible_modes={ViewMode.CONTRACT_LEDGER},
    ),
    GridColumn(
        "led_vendor_name",
        "供应商名称",
        G_LEDGER,
        editable=True,
        width=180,
        dropdown="vendors",
        visible_modes={ViewMode.CONTRACT_LEDGER},
    ),
    # 合同口径(owner 2026-06-20): 供应商名右加「识别供应商名称」, 与流程/科目视角同一套
    # VendorResolver 归一(标准供应商), 才能与流程「识别供应商名称」同基准比对(R3 对齐硬前提)。
    # 人工选择保存为独立识别覆盖，不改左侧合同原始供应商名称。
    GridColumn(
        "led_recognized_vendor",
        "识别供应商名称",
        G_LEDGER,
        editable=True,
        width=180,
        dropdown="vendors",
        visible_modes={ViewMode.CONTRACT_LEDGER},
    ),
    GridColumn(
        "led_contracting_method",
        "承包方式",
        G_LEDGER,
        editable=True,
        width=120,
        visible_modes={ViewMode.CONTRACT_LEDGER},
    ),
    GridColumn(
        "led_contract_amount",
        "合同金额",
        G_LEDGER,
        editable=True,
        align="right",
        width=130,
        is_amount=True,
        visible_modes={ViewMode.CONTRACT_LEDGER},
    ),
    GridColumn(
        "led_award_status",
        "投标状态",
        G_LEDGER,
        editable=True,
        width=110,
        dropdown="award_status",
        visible_modes={ViewMode.CONTRACT_LEDGER},
    ),
    GridColumn(
        "led_signed_date",
        "报价/签订日期",
        G_LEDGER,
        editable=True,
        width=130,
        visible_modes={ViewMode.CONTRACT_LEDGER},
    ),
    GridColumn(
        "led_split_project",
        "合同拆分项目",
        G_LEDGER,
        editable=True,
        width=170,
        dropdown="projects",
        visible_modes={ViewMode.CONTRACT_LEDGER},
    ),
    GridColumn(
        "led_scope_code",
        "合同拆分Cost Code",
        G_LEDGER,
        editable=True,
        width=200,
        dropdown="cost_codes",
        visible_modes={ViewMode.CONTRACT_LEDGER},
    ),
    GridColumn(
        "led_scope_split_amount",
        "对应项目及Cost Code拆分合同金额",
        G_LEDGER,
        editable=True,
        align="right",
        width=210,
        is_amount=True,
        visible_modes={ViewMode.CONTRACT_LEDGER},
    ),
    GridColumn(
        "led_remark",
        "备注",
        G_LEDGER,
        editable=True,
        width=180,
        visible_modes={ViewMode.CONTRACT_LEDGER},
    ),
    # owner 2026-06-27: 预览链接 / 下载链接(导入表格自带·只读; 科目视角双击/右键可打开网址)。
    GridColumn(
        "led_preview_link",
        "预览链接",
        G_LEDGER,
        editable=False,
        width=200,
        visible_modes={ViewMode.CONTRACT_LEDGER},
    ),
    GridColumn(
        "led_download_link",
        "下载链接",
        G_LEDGER,
        editable=False,
        width=200,
        visible_modes={ViewMode.CONTRACT_LEDGER},
    ),
    # ----- 无流程成本视角 (手动录入没走流程的费用, 计入动态成本) -----
    # 项目/Cost Code/收款单位 = 与科目视角识别单元格同款下拉单选(projects/cost_codes/vendors)。
    # 支付时间 = 8 位 YYYYMMDD(付款视角按它分月, 保存处校验)。是否计入动态默认「是」, 改「否」即从
    # 科目/供应商/费用类别/付款 全部排除(但仍显示在本表, 可在此改回是)。
    GridColumn(
        "op_project",
        "项目名称",
        G_OFF_PROCESS,
        editable=True,
        width=200,
        dropdown="projects",
        visible_modes={ViewMode.OFF_PROCESS_COST},
    ),
    GridColumn(
        "op_attributed_contract",
        "归属合同",
        G_OFF_PROCESS,
        editable=True,
        width=240,
        dropdown="contracts",
        visible_modes={ViewMode.OFF_PROCESS_COST},
    ),
    GridColumn(
        "op_cost_code",
        "费用所属Cost Code",
        G_OFF_PROCESS,
        editable=True,
        width=220,
        dropdown="cost_codes",
        visible_modes={ViewMode.OFF_PROCESS_COST},
    ),
    GridColumn(
        "op_amount",
        "费用金额",
        G_OFF_PROCESS,
        editable=True,
        align="right",
        width=130,
        is_amount=True,
        visible_modes={ViewMode.OFF_PROCESS_COST},
    ),
    GridColumn(
        "op_paid_amount",
        "已付款",
        G_OFF_PROCESS,
        editable=False,
        align="right",
        width=130,
        is_amount=True,
        visible_modes={ViewMode.OFF_PROCESS_COST},
    ),
    GridColumn(
        "op_cost_item",
        "费用事项",
        G_OFF_PROCESS,
        editable=True,
        width=180,
        visible_modes={ViewMode.OFF_PROCESS_COST},
    ),
    GridColumn(
        "op_cost_desc",
        "费用描述",
        G_OFF_PROCESS,
        editable=True,
        width=220,
        visible_modes={ViewMode.OFF_PROCESS_COST},
    ),
    GridColumn(
        "op_payee",
        "收款单位",
        G_OFF_PROCESS,
        editable=True,
        width=180,
        dropdown="vendors",
        visible_modes={ViewMode.OFF_PROCESS_COST},
    ),
    GridColumn(
        "op_pay_date",
        "支付时间",
        G_OFF_PROCESS,
        editable=True,
        width=120,
        align="center",
        visible_modes={ViewMode.OFF_PROCESS_COST},
    ),
    GridColumn(
        "op_include_dynamic",
        "是否计入动态",
        G_OFF_PROCESS,
        editable=True,
        width=110,
        align="center",
        dropdown="yes_no",
        visible_modes={ViewMode.OFF_PROCESS_COST},
    ),
    # ----- 跨项目成本汇总视角 -----
    GridColumn(
        "summary_project_id",
        "项目编号",
        G_SUMMARY_PROJECT,
        editable=False,
        width=110,
        visible_modes={ViewMode.COST_SUMMARY},
    ),
    GridColumn(
        "summary_project_name",
        "项目名称",
        G_SUMMARY_PROJECT,
        editable=False,
        width=220,
        visible_modes={ViewMode.COST_SUMMARY},
    ),
    GridColumn(
        "summary_project_type",
        "项目类型",
        G_SUMMARY_PROJECT,
        editable=False,
        width=110,
        visible_modes={ViewMode.COST_SUMMARY},
    ),
    GridColumn(
        "summary_cost_owner",
        "成本经办人",
        G_SUMMARY_PROJECT,
        editable=False,
        width=120,
        visible_modes={ViewMode.COST_SUMMARY},
    ),
    GridColumn(
        "summary_latest_progress",
        "最新进度",
        G_SUMMARY_PROJECT,
        editable=False,
        width=120,
        visible_modes={ViewMode.COST_SUMMARY},
    ),
    GridColumn(
        "summary_area_type",
        "面积类型",
        G_SUMMARY_PROJECT,
        editable=False,
        width=110,
        visible_modes={ViewMode.COST_SUMMARY},
    ),
    GridColumn(
        "summary_area",
        "面积",
        G_SUMMARY_PROJECT,
        editable=False,
        align="right",
        width=100,
        visible_modes={ViewMode.COST_SUMMARY},
    ),
    GridColumn(
        "summary_budget_amount",
        "预算金额",
        G_SUMMARY_COST,
        editable=False,
        align="right",
        width=120,
        visible_modes={ViewMode.COST_SUMMARY},
        is_amount=True,
    ),
    GridColumn(
        "summary_budget_unit_metric",
        "预算单方指标",
        G_SUMMARY_COST,
        editable=False,
        align="right",
        width=130,
        visible_modes={ViewMode.COST_SUMMARY},
    ),
    GridColumn(
        "summary_dynamic_cost",
        "动态成本",
        G_SUMMARY_COST,
        editable=False,
        align="right",
        width=120,
        visible_modes={ViewMode.COST_SUMMARY},
        is_amount=True,
    ),
    GridColumn(
        "summary_dynamic_unit_metric",
        "动态单方指标",
        G_SUMMARY_COST,
        editable=False,
        align="right",
        width=130,
        visible_modes={ViewMode.COST_SUMMARY},
    ),
    GridColumn(
        "summary_incurred_cost",
        "已发生成本",
        G_SUMMARY_COST,
        editable=False,
        align="right",
        width=120,
        visible_modes={ViewMode.COST_SUMMARY},
        is_amount=True,
    ),
    GridColumn(
        "summary_pending_cost",
        "待发生成本",
        G_SUMMARY_COST,
        editable=False,
        align="right",
        width=120,
        visible_modes={ViewMode.COST_SUMMARY},
        is_amount=True,
    ),
    GridColumn(
        "summary_pending_cost_note",
        "待发生成本备注",
        G_SUMMARY_COST,
        editable=False,
        width=170,
        visible_modes={ViewMode.COST_SUMMARY},
    ),
    GridColumn(
        "summary_budget_overrun",
        "预算超支",
        G_SUMMARY_STATUS,
        editable=False,
        align="right",
        width=120,
        visible_modes={ViewMode.COST_SUMMARY},
        is_amount=True,
    ),
    # owner 2026-06-24 大改造规则 5/6/7: 成本汇总加预算结余, 与超支严格互斥, 项目级 = max(0, 预算-动态)
    GridColumn(
        "summary_budget_surplus",
        "预算结余",
        G_SUMMARY_STATUS,
        editable=False,
        align="right",
        width=120,
        visible_modes={ViewMode.COST_SUMMARY},
        is_amount=True,
    ),
    GridColumn(
        "summary_paid_amount",
        "累计已付款",
        G_SUMMARY_PAYMENT,
        editable=False,
        align="right",
        width=120,
        visible_modes={ViewMode.COST_SUMMARY},
        is_amount=True,
    ),
    GridColumn(
        "summary_paid_dynamic_ratio",
        "付款/动态比例",
        G_SUMMARY_PAYMENT,
        editable=False,
        align="right",
        width=120,
        visible_modes={ViewMode.COST_SUMMARY},
        is_percent=True,
    ),
    GridColumn(
        "summary_remaining_payment",
        "剩余未付款",
        G_SUMMARY_PAYMENT,
        editable=False,
        align="right",
        width=120,
        visible_modes={ViewMode.COST_SUMMARY},
        is_amount=True,
    ),
]


for _key, _label, _width in (
    ("csd_sequence", "序号", 60), ("csd_code", "一级科目代码", 160),
    ("csd_budget", "预算金额", 130), ("csd_cost", "成本", 130),
    ("csd_difference", "差异金额", 130), ("csd_rate", "差异率", 100),
    ("csd_building_budget", "预算建面指标", 130), ("csd_building_cost", "成本建面指标", 130),
    ("csd_building_difference", "建面指标差异", 130), ("csd_living_budget", "预算生活面积指标", 140),
    ("csd_living_cost", "成本生活面积指标", 140), ("csd_living_difference", "生活面积指标差异", 140),
):
    COLUMNS.append(GridColumn(_key, _label, "cost_summary_detail", width=_width,
        visible_modes={ViewMode.COST_SUMMARY_DETAIL}, align="left" if _key == "csd_code" else "right",
        is_amount=_key not in {"csd_code", "csd_sequence", "csd_rate"}, is_percent=_key == "csd_rate",
        no_footer_sum=_key.startswith(("csd_building_", "csd_living_"))))

COLUMN_BY_KEY = {c.key: c for c in COLUMNS}
GROUP_BY_ID = {g.group_id: g for g in GROUPS}

# 条7(owner): 项目信息视角的面积列要在固定合计行求和(各面积列各自合计=总面积)。批量标记 is_amount;
# 「面积类型」是文字(key 以 _type 结尾, 不以 _area 结尾)自动排除。
for _pi_col in COLUMNS:
    if ViewMode.PROJECT_INFO in _pi_col.visible_modes and _pi_col.key.endswith("_area"):
        _pi_col.is_amount = True


# 科目视角重做 A(2026-06-12): COST_CODE 视角的「列顺序 + 5 大类归属」唯一真相源。
# owner 第二轮拍板的 5 分类: 成本科目 / 预算(7列) / 动态成本(动态+已发生+待发生+待发生备注+
# 合同范围+合同金额) / 付款信息(累计已付款…是否超付) / 流程信息(归属合同+识别码+流程明细+下载)。
# 归属合同(attributed_contract)owner 未单列 → 归「流程信息」(剩余, 是逐流程列), 待 owner 确认。
# visible_columns(COST_CODE) 按此重排 + 把每列 group_id remap 到所属大类; +/- 折叠与列菜单
# 经 group_member_keys 也据此取大类成员。**改这里即改科目视角列布局, 不影响任何其它视角。**
COST_CODE_LAYOUT: List[Tuple[str, List[str]]] = [
    (G_CC_SUBJECT, ["cc_code", "cc_desc_zh"]),
    (
        G_CC_BUDGET,
        [
            "bg_item",
            "bg_desc",
            "bg_qty",
            "bg_unit",
            "bg_price",
            "bg_amount",
            "bg_remark",
        ],
    ),
    (
        G_CC_DYNAMIC,
        [
            "subject_dynamic_cost",
            "subject_incurred_dynamic_cost",
            "subject_unincurred_dynamic_cost",
            "subject_unincurred_remark",
            "subject_budget_overrun",
            "subject_budget_surplus",
            "subject_contract_names",
            "subject_contract_amount",
        ],
    ),
    # owner 2026-06-15「删掉」: 科目视角不再有「付款信息」大类(5 列对应单合同, 科目按码汇总填不出数)。
    (
        G_CC_FLOW,
        [
            "attributed_contract",
            "sw_cost_code",
            "recognized_cost_code",
            "flow_detail",
            "flow_amount",
            "split_amount",
            "include_in_dynamic",
            "payer",
            "payee",
            "recognized_vendor_name",
            "project_name",
            "recognized_project_name",
            "flow_type",
            "request_no",
            "flow_ledger_comparison",
            "flow_url",
            "flow_status",
            "attachment",
            "split_row_type",
            "split_basis",
            "remark",
            "adjustment_log",
            "download_info",
        ],
    ),
]


def group_member_keys(group_id: str, mode: ViewMode) -> List[str]:
    """该视角下属于 ``group_id`` 的全部列 key(含当前被隐藏的), 供 +/- 折叠/展开取成员。

    科目视角重做 A: COST_CODE 视角的列被 remap 到 4 个 super-group, 故按 COST_CODE_LAYOUT 取;
    其它视角按列定义里的静态 group_id(行为与旧 ``_v2_column_keys_for_group`` 等价)。"""
    if mode == ViewMode.COST_CODE:
        for sid, keys in COST_CODE_LAYOUT:
            if sid == group_id:
                return [k for k in keys if k in COLUMN_BY_KEY]
    return [c.key for c in COLUMNS if c.group_id == group_id and c.visible_in(mode)]


# 科目视角「横向 4 级 Excel outline」(大改造III Step5) —— owner 2026-06-13 给定的 4 套列集。
# 左上角格子竖排「列 ①②③④」切换显示哪一套; 第 4 级 = 全部列(不在表里 → None)。
# 出厂默认如下; 用户可右键角落「配置列集」覆盖, 覆盖值经 SettingsDAO 持久化(cost_code_col_sets)。
# 注: cc_code 是科目身份列, 任何级别都应保留(配置弹窗里强制勾选)。
_CC_COL_L1 = [
    "cc_code",
    "cc_desc_zh",
    "bg_amount",
    "subject_dynamic_cost",
    "subject_incurred_dynamic_cost",
    "subject_unincurred_dynamic_cost",
    "subject_budget_overrun",
    "subject_budget_surplus",
    "flow_detail",
    "split_amount",
    "request_no",
]
_CC_COL_L2 = _CC_COL_L1 + ["subject_contract_names", "subject_contract_amount"]
_CC_COL_L3 = _CC_COL_L2 + [
    "bg_qty",
    "bg_unit",
    "bg_price",
    "subject_unincurred_remark",
    "recognized_cost_code",
    "include_in_dynamic",
    "recognized_vendor_name",
]
COST_CODE_COLUMN_LEVELS: Dict[int, List[str]] = {1: _CC_COL_L1, 2: _CC_COL_L2, 3: _CC_COL_L3}
# 身份列: 配置弹窗里恒勾、不可取消(否则一行没了 Cost Code 没法看)。
COST_CODE_COLUMN_MANDATORY = ("cc_code",)

# ★大改造III(owner 2026-06-13): 把左上角行列 outline 推广到多视图。各视图一套出厂默认列集
# (列①最简→列④全部); 用户右键角落可改、按视图持久化。第 4 级恒=全部列(不在表里)。
COLUMN_LEVELS_BY_MODE: Dict[ViewMode, Dict[int, List[str]]] = {
    ViewMode.COST_CODE: COST_CODE_COLUMN_LEVELS,
    # 科目释义字典(5 列): code+中文 → +英文 → +中文范围 → 全部(+英文范围)。
    ViewMode.COST_CODE_DICT: {
        1: ["ccd_code", "ccd_desc_zh"],
        2: ["ccd_code", "ccd_desc_zh", "ccd_desc"],
        3: ["ccd_code", "ccd_desc_zh", "ccd_desc", "ccd_scope_zh"],
    },
    # 费用类别默认层级只展示可直接归类的预算/已发生及说明；无权威分配依据的
    # 待发生/动态/超支/结余仅在「全部列」中保留为空白提示列。
    ViewMode.FEE_CATEGORY: {
        1: [
            "fee_category",
            "fee_cc_code",
            "fee_budget_amount",
            "fee_incurred_dynamic_cost",
        ],
        2: [
            "fee_category",
            "fee_cc_code",
            "fee_budget_amount",
            "fee_incurred_dynamic_cost",
            "fee_cc_desc_zh",
        ],
        3: [
            "fee_category",
            "fee_cc_code",
            "fee_budget_amount",
            "fee_incurred_dynamic_cost",
            "fee_cc_desc_zh",
            "fee_notes",
        ],
    },
}
# 各视图的身份列(配置弹窗恒勾不可取消)。
COLUMN_LEVEL_MANDATORY_BY_MODE: Dict[ViewMode, tuple] = {
    ViewMode.COST_CODE: COST_CODE_COLUMN_MANDATORY,
    ViewMode.COST_CODE_DICT: ("ccd_code",),
    ViewMode.FEE_CATEGORY: ("fee_category", "fee_cc_code"),
}


def view_has_column_levels(mode: ViewMode) -> bool:
    """该视图是否启用横向「列级别」outline(左上角竖排列按钮)。"""
    return mode in COLUMN_LEVELS_BY_MODE


def column_level_keys(mode: ViewMode, level: int, custom: Optional[Dict[int, List[str]]] = None):
    """某视图第 ``level`` 级横向 outline 应显示的列 key 集合(恒含该视图身份列)。

    ``level`` ≥ 4 或无该级定义 → 返回 ``None`` = 显示全部列。``custom`` 为用户右键配置覆盖。
    大改造III(owner 2026-06-13 推广多视图)。"""
    sets = dict(COLUMN_LEVELS_BY_MODE.get(mode, {}))
    if custom:
        for k, v in custom.items():
            if v:
                sets[int(k)] = list(v)
    keys = sets.get(int(level))
    if not keys:
        return None
    return set(keys) | set(COLUMN_LEVEL_MANDATORY_BY_MODE.get(mode, ()))


def cost_code_column_level_keys(level: int, custom: Optional[Dict[int, List[str]]] = None):
    """COST_CODE 视角列级别(保留兼容旧调用/测试; = column_level_keys(COST_CODE, ...))。"""
    return column_level_keys(ViewMode.COST_CODE, level, custom)


# Speed/Payment/Ramp 原始流程列的页面级不变量。识别/拆分列是人工修正
# seam；这些源事实不能被过期 UI、undo 命令或直接 controller 调用覆盖。
SOURCE_AUTHORITY_READONLY_GRID_KEYS = frozenset(
    {
        "sw_cost_code",
        "project_name",
        "flow_detail",
        "payer",
        "payee",
        "flow_type",
        "request_no",
        "flow_status",
        "attachment",
        "split_row_type",
        "split_basis",
        # Internal schema aliases are included for defense in depth even though
        # current grids publish the visible keys above.
        "desc_cost_code",
        "desc_project",
        "desc_project_addr",
        "sw_project_addr",
        "desc_reason",
        "desc_details",
        "flow_split_amount",
        "status",
        "has_attachment",
        "url",
        "attachment_count",
        "d_door_numbers",
        "fg_door_numbers",
    }
)


# 管理员可人工覆盖的原始流程例外白名单。
ADMIN_EDITABLE_KEYS = {
    "flow_amount",  # 用户明确规定的唯一例外：管理员可修改流程金额。
}


# owner 2026-06-07: 供应商视角 = 可编辑标准供应商主数据表, 每收款单位只一行。
# 动态成本大改造 II R3: 删「流程金额」列, 收款单位右侧加「承包范围」, 留「流程拆分金额」。
SUPPLIER_VISIBLE_KEYS = ("vendor_id", "supplier_name", "vendor_scope_of_work", "vendor_scope_cost_codes", "split_amount")


def _group_collapse_keep_key(group_id: str, keys: Sequence[str], hidden: Set[str]) -> str:
    """折叠时该组要保留可见的「代表列」键(item4)。

    优先用该组 ``collapse_total_key``(语义总额列, 折叠后显示「合计」); 若该组未配置或代表列
    已被用户手动隐藏, 退回「首个未隐藏列」(再不行 keys[0]), 保证 +/- 图标仍有列可点。"""
    ks = [str(k) for k in (keys or [])]
    if not ks:
        return ""
    grp = GROUP_BY_ID.get(group_id)
    keep = getattr(grp, "collapse_total_key", None) if grp is not None else None
    if keep in ks and keep not in (hidden or set()):
        return str(keep)
    return next((k for k in ks if k not in (hidden or set())), ks[0])


def apply_group_toggle(
    group_id: str,
    group_keys: Sequence[str],
    hidden_keys: Set[str],
    collapsed_groups: Set[str],
    collapse_hidden_by_group: dict,
) -> Tuple[Set[str], Set[str], dict]:
    """Excel 列组折叠/展开的纯逻辑（动态成本大改造 II, R5; item4 收成合计列）。

    - **折叠**: 隐藏该组「除代表列外、且当前未被用户手动隐藏」的列, 并记录本次折叠隐藏了哪些键;
      代表列(``collapse_total_key``, 无配置则首列)保留——表头把它的列名改显「合计」(见
      ``collapsed_total_label``), 即 owner 要的「横向折叠收成一个合计列」。
    - **展开**: 只恢复「本次折叠隐藏」的键, **不动用户手动隐藏的列**(修原 difference_update 会
      把手动隐藏列一并展开的问题)。

    返回 ``(new_hidden, new_collapsed, new_collapse_hidden_map)`` 全为新对象, 不改入参。"""
    keys = [str(k) for k in (group_keys or [])]
    hidden = set(hidden_keys or set())
    collapsed = set(collapsed_groups or set())
    cmap = {g: set(v) for g, v in (collapse_hidden_by_group or {}).items()}
    if not keys:
        return hidden, collapsed, cmap
    if group_id in collapsed:
        for k in cmap.get(group_id, set()):
            hidden.discard(k)
        collapsed.discard(group_id)
        cmap.pop(group_id, None)
    else:
        keep = _group_collapse_keep_key(group_id, keys, hidden)
        newly = {k for k in keys if k != keep and k not in hidden}
        hidden |= newly
        collapsed.add(group_id)
        cmap[group_id] = newly
    return hidden, collapsed, cmap


def collapsed_total_label(
    group_id: str, col_key: str, collapsed_groups: Set[str], default_label: str
) -> str:
    """折叠态下该组「代表列」显示「合计」(item4 横向折叠收成合计列); 其余列/未折叠原样。

    纯函数(无 Qt), 供 GroupedHeader 画第二行列名时调用, 也便于单测。"""
    if group_id in (collapsed_groups or set()):
        grp = GROUP_BY_ID.get(group_id)
        if grp is not None and getattr(grp, "collapse_total_key", None) == col_key:
            try:
                return _ui_t("grid.column.collapsed_total")
            except Exception:
                return "合计"
    return default_label


def visible_columns(mode: ViewMode, hidden_keys: Optional[Set[str]] = None) -> List[GridColumn]:
    import dataclasses

    hidden = set(hidden_keys or ())
    if mode == ViewMode.SUPPLIER:
        by_key = {c.key: c for c in COLUMNS}
        cols: List[GridColumn] = []
        for key in SUPPLIER_VISIBLE_KEYS:
            if key in hidden or key not in by_key:
                continue
            col = by_key[key]
            if key == "split_amount":
                # 复用 split_amount 单元格值, 但供应商视角下标题=「流程拆分金额」且只读(聚合值)。
                col = dataclasses.replace(col, label="流程拆分金额", editable=False)
            cols.append(col)
        return cols
    if mode == ViewMode.COST_CODE:
        # 科目视角重做 A: 按 COST_CODE_LAYOUT 重排 + 把每列 group_id remap 到 4 大类 super-group。
        # 只此一处影响科目视角列布局; 其它视角走下面原路径, 列与分组完全不变。
        cols = []
        for super_id, keys in COST_CODE_LAYOUT:
            for key in keys:
                if key in hidden:
                    continue
                col = COLUMN_BY_KEY.get(key)
                if col is None:
                    continue
                cols.append(dataclasses.replace(col, group_id=super_id))
        return cols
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

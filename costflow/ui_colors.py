"""CostFlow 单元格「颜色设计语言」——全应用唯一颜色来源 + 图例。

owner 要求（ROUND 4 ③）：把单元格颜色含义统一定义成一套设计语言，写进代码常量 +
文档；并为"用户手动编辑过"的单元格新增一个专属颜色（区别于识别异常的黄/红等）。

设计原则
--------
* 不同颜色 = 不同含义；一个含义只用一个色值。
* 同一格可能命中多个状态时的优先级（高 → 低）：
  复核红(WARN) > 用户手动编辑(USER_EDITED) > 用户补充(USER_SUPPLEMENT) >
  识别待确认(RECOGNITION_PENDING) > 行层级底色(LEVEL_*)。
  （上色代码在 presenter，按此顺序后写覆盖先写。）
* 行层级底色用同一**冷色蓝**渐变（越深=越下级），刻意避开暖色告警family（黄/红/橙/绿/紫），
  这样识别待确认黄 / 复核红 等单元格告警色能在层级底色上明显跳出（owner ③）。

历史上这些色值散落在 split_engine / presenter / excel_header_menu / cost_code。
本模块集中之，旧处改为引用本模块（值不变）。
"""

from __future__ import annotations

from dataclasses import dataclass

# ── 行层级底色（Phase 4.2 / item 1.⑩）────────────────────────────────────
LEVEL_L0 = "#FFFFFF"  # 无需拆分行：白
LEVEL_L1 = "#E3F2FD"  # 一级（多项目汇总行）：浅蓝
LEVEL_L2 = "#BBDEFB"  # 二级（拆分子行）：中蓝（原浅黄，与识别黄太近，③ 改冷色）
LEVEL_L3 = "#90CAF9"  # 三级（再拆分行）：深蓝（原粉，③ 改冷色，渐变越深=越下级）

# ── 复核 / 异常（红）item 1.② ──────────────────────────────────────────
WARN = "#FFCDD2"  # 数量/合计不一致、平均分配、未知 Cost Code 等需复核

# ── 识别（黄）item 1C-2 ────────────────────────────────────────────────
RECOGNITION_PENDING = "#FFF59D"  # 项目识别为「多义」或「识别不出」，待确认
SUGGESTION = "#FFF8E1"  # 浅黄：系统建议（弱提示）/ 表尾合计底色

# ── 用户操作 ───────────────────────────────────────────────────────────
USER_SUPPLEMENT = "#E8F5E9"  # 绿：用户「补充」了原本为空的值（如 payee 填空）
# 新增（owner ③）：用户「手动修改」了原有值。取浅紫，与黄/绿/蓝/粉系明显区分。
# 值可由 owner 调整；提交5 才真正应用上色。
USER_EDITED = "#E1BEE7"

# ── 未确认项目（粉红）────────────────────────────────────────────────
UNCONFIRMED_BG = "#FCE8E6"  # 成本汇总里「未确认/未识别」项目行底色
UNCONFIRMED_FG = "#B3261E"  # 其文字色（深红）
DANGER_FG = "#B71C1C"  # 深红文字：未确认合同金额 / 预算超支等强提示

# ── 超付（红底白字）──────────────────────────────────────────────────
OVERPAID_BG = "#F44336"
OVERPAID_FG = "#FFFFFF"

# ── 表尾合计 ───────────────────────────────────────────────────────────
FOOTER_BG = "#FFF8E1"  # = SUGGESTION 同色（合计行底色）
FOOTER_FG = "#3C2A00"  # 深棕文字


@dataclass(frozen=True)
class LegendEntry:
    hex: str
    name: str
    meaning: str


# 颜色图例（设计语言）。excel_header_menu 的「颜色筛选」标签、文档都从这里取。
LEGEND: tuple[LegendEntry, ...] = (
    LegendEntry(RECOGNITION_PENDING, "黄·待确认", "项目识别为多义或识别不出，需人工确认"),
    LegendEntry(WARN, "红·复核", "金额/数量/合计不一致、平均分配、未知 Cost Code，需复核"),
    LegendEntry(USER_SUPPLEMENT, "绿·补充", "用户补充了原本为空的值（如付款单位）"),
    LegendEntry(USER_EDITED, "紫·已编辑", "用户手动修改了原有值"),
    LegendEntry(SUGGESTION, "浅黄·建议", "系统建议 / 合计行底色"),
    LegendEntry(UNCONFIRMED_BG, "粉·未确认", "未确认 / 未识别项目"),
    LegendEntry(OVERPAID_BG, "红底白字·超付", "累计已付超过合同金额"),
    LegendEntry(LEVEL_L1, "浅蓝·一级行", "一级行（多项目汇总）"),
    LegendEntry(LEVEL_L2, "中蓝·二级行", "二级行（拆分子行）"),
    LegendEntry(LEVEL_L3, "深蓝·三级行", "三级行（再拆分行）"),
)

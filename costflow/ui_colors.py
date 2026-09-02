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

# ═══════════════════════════════════════════════════════════════════════
# owner 精简色规则 (2026-06-06): 不要五颜六色, 一个含义一种色, 共 6 种主色。
#   1) 拆分项目行+拆分科目行 → 一种色  LEVEL_SUB
#   2) 用户改任一单元格 → 一种色  USER_MODIFIED
#   3) 识别项目名称/识别供应商名称「有误(无法对应)」→ 一种色  RECOGNITION_UNMATCHED
#   4) 识别项目名称/识别供应商名称「为空」          → 一种色  RECOGNITION_EMPTY
#   另: 一级汇总行 LEVEL_L1; 金额/数量复核 WARN(红)。
# 同一格多状态优先级(高→低): 复核红 > 用户修改 > 识别为空 > 识别有误 > 行层级底色。
#
# ★★★ 铁律 (owner 2026-06-07, 任何 AI 不得打破) ★★★
#   USER_MODIFIED(紫) 永远且只表示「用户**亲手改过本单元格**」。
#   - 禁止用紫表示"已确认/已识别/系统状态"等任何非"用户手改本格"的含义。
#   - 只读/回显格(如拆分科目行回显父项目识别)绝不上紫——它没被用户改过本格。
#   - 识别为空=灰(RECOGNITION_EMPTY), 识别有误/多义=黄(RECOGNITION_UNMATCHED), 这两者是
#     "识别质量"信息色, 与"用户改没改过"无关, 不要混用。
# ═══════════════════════════════════════════════════════════════════════
# ── 行层级底色 ───────────────────────────────────────────────────────────
LEVEL_L0 = "#FFFFFF"  # 无需拆分行：白
LEVEL_L1 = "#E3F2FD"  # 一级（多项目汇总行）：浅蓝
LEVEL_SUB = "#C8E6C9"  # 二级 + 三级（拆分子行）：淡绿。
# 旧值 #BBDEFB 与科目视角 LEVEL_BG[1]、供应商/指标视角底色同为蓝系 → 难以分辨；
# 改用淡绿（完全未被其他视角/告警色占用）后与所有蓝系视图明显区隔。
LEVEL_L2 = LEVEL_SUB  # 兼容别名
LEVEL_L3 = LEVEL_SUB  # 兼容别名

# 科目视角(大改造III Step C)的清爽层级底色: 一级深、二级中、三级浅(蓝系)。
# 单一来源 —— presenter(科目视角)与 payment_widget(付款视角上表)共用, 保证两处颜色一致。
COST_CODE_LEVEL_BG = {1: "#BFD2EA", 2: "#DBE7F3", 3: "#F1F6FB"}

# ── 复核 / 异常（红）──────────────────────────────────────────────────
WARN = "#FFCDD2"  # 金额/数量/合计不一致、平均分配、未知 Cost Code 等需复核

# ── 识别状态(两种, owner 要求分开) ───────────────────────────────────────
RECOGNITION_UNMATCHED = "#FFF59D"  # 黄：识别项目名称/识别供应商名称有误(无法对应标准库/多义)
RECOGNITION_EMPTY = "#E0E0E0"  # 灰：识别项目名称/识别供应商名称为空
RECOGNITION_PENDING = RECOGNITION_UNMATCHED  # 兼容别名(原"待确认"= 有误)

# ── 用户修改(统一一种色) ────────────────────────────────────────────────
USER_MODIFIED = "#E1BEE7"  # 紫：用户手动修改/补充过的任一单元格
USER_EDITED = USER_MODIFIED  # 兼容别名
USER_SUPPLEMENT = USER_MODIFIED  # 兼容别名(原绿"补充"→ 统一紫)

# ── 本次导入/新增(浅黄, 持续到保存) ──────────────────────────────────────
# 条27: 导入承包范围/工人/合同/科目释义后, 新增或更新的行就地标浅黄, 让 owner 一眼看到
# 「这次进来了哪些行」, 持续到点「保存到本地」才清除(非定时)。流程视角数据源更新的新增行(R13)
# 也复用此色(那处是瞬时~6秒)。刻意比 SUGGESTION(#FFF8E1)更暖, 与表尾/建议底色区分。
IMPORTED_NEW = "#FFF6C8"

# ── 撤销/重做定位高亮(瞬时, 非单元格状态) ───────────────────────────────
# WPS 式多步撤销/重做: 撤销或重做到某一步后, 自动跳到那一格并亮色闪一下(~1.8s 后淡出),
# 方便用户立刻看到「改的是哪一格」。刻意比识别黄(#FFF59D)更亮更暖, 在任何底色上都跳出;
# 它是一次性导航高亮, 不代表单元格的任何持久状态(用完即清), 故不进 LEGEND 设计语言。
HIGHLIGHT_JUMP = "#FFE082"  # 亮琥珀: 撤销/重做后定位的那一格

# ── 成本汇总 / 表尾(结构色, 非数据格告警) ───────────────────────────────
SUGGESTION = "#FFF8E1"  # 浅黄：系统建议 / 表尾合计底色
UNCONFIRMED_BG = "#FCE8E6"  # 成本汇总「未确认/未识别」项目行底色
UNCONFIRMED_FG = "#B3261E"  # 其文字色（深红）
DANGER_FG = "#B71C1C"  # 深红文字：未确认合同金额 / 预算超支等强提示
OVERPAID_BG = "#F44336"  # 超付（红底白字）
OVERPAID_FG = "#FFFFFF"
FOOTER_BG = "#FFF8E1"  # 合计行底色（= SUGGESTION）
FOOTER_FG = "#3C2A00"  # 深棕文字


@dataclass(frozen=True)
class LegendEntry:
    hex: str
    name: str
    meaning: str


# 颜色图例（设计语言）。excel_header_menu 的「颜色筛选」标签、文档都从这里取。
LEGEND: tuple[LegendEntry, ...] = (
    LegendEntry(
        RECOGNITION_UNMATCHED,
        "黄·识别有误",
        "识别项目名称/识别供应商名称无法对应标准库(或多义)，需确认",
    ),
    LegendEntry(RECOGNITION_EMPTY, "灰·识别为空", "识别项目名称/识别供应商名称为空"),
    LegendEntry(USER_MODIFIED, "紫·已修改", "用户手动修改/补充过的单元格"),
    LegendEntry(WARN, "红·复核", "金额/数量/合计不一致，需复核"),
    LegendEntry(LEVEL_L1, "浅蓝·流程行", "流程行(原一级汇总行)"),
    LegendEntry(LEVEL_SUB, "绿·拆分行", "拆分项目行/拆分科目行"),
    LegendEntry(IMPORTED_NEW, "浅黄·本次导入", "本次导入/新增的行，持续到保存"),
)

"""「是否计入动态」(include-in-dynamic) 规则 —— 唯一口径, 供成本汇总/供应商求和与列展示共用。

owner 2026-06-07:
- 默认: 流程类型 ∈ {Speed Lark, Ramp, Payment - Project Expense (Hard Cost)} 且
  流程状态 ∈ {Approved, Under Review, Ramp} → "是"; 否则空。
- 默认值**按当前流程类型+状态实时计算**(状态变 → 自动跟随; 例如 Under Review→Recalled 自动变空),
  不存储、无过期问题。
- 用户可逐行覆盖(存 cell_state 的 ``include_in_dynamic`` 列, 受 is_user_modified 保护); 覆盖优先于默认。
- 成本汇总视角 / 供应商视角的金额求和 = 仅统计 in-dynamic 为真的取数叶子(无需拆分行/拆分科目行),
  按识别项目名称 / 识别收款单位去重。这样界面如何筛选都不影响合计, 只有数据源变 / 用户改单元格 / 增删行才变。
"""

from __future__ import annotations

import os

from costflow.schema import display_flow_type_of, status_text_of

# cell_state / grid 列 key。
INCLUDE_IN_DYNAMIC_COL = "include_in_dynamic"

DYNAMIC_FLOW_TYPES = {
    "Speed Lark",
    "Ramp",
    "Payment - Project Expense (Hard Cost)",
}
DYNAMIC_STATUSES = {"Approved", "Under Review", "Ramp"}

#: D5(2026-06-26 财务正确·owner 拍板): 被打回(Rejected)/撤回(Recalled)的流程**硬排除**动态成本——
#: 即便用户之前手动覆盖了"是"也不计入。理由: 被打回/撤回的流程还计入动态成本是财务硬错误; 用户那条"是"
#: 是在被打回**之前**设的、已过时。该失效覆盖会在重导分诊(R2)写入冲突复核提醒用户重新决定。
#: flag=COSTFLOW_REJECTED_HARD_EXCLUDE(默认开, 置 0 回到"尊重用户覆盖"旧口径, 供回退/对照)。
HARD_EXCLUDE_STATUSES = {"Rejected", "Recalled"}
REJECTED_HARD_EXCLUDE = os.environ.get("COSTFLOW_REJECTED_HARD_EXCLUDE", "1") != "0"

_TRUE_FLAG_VALUES = frozenset({"是", "yes", "true", "1", "y", "on"})
_FALSE_FLAG_VALUES = frozenset({"否", "no", "false", "0", "n", "off"})


def parse_in_dynamic_override(value) -> bool | None:
    """Parse persisted/API include-in-dynamic values without using UI text as identity.

    ``None`` means no recognized override, so callers can apply their domain
    default. Historical Chinese values and current API boolean/English values
    remain compatible during the storage migration.
    """
    if isinstance(value, bool):
        return value
    if value is None:
        return None
    normalized = str(value).strip().casefold()
    if normalized in _TRUE_FLAG_VALUES:
        return True
    if normalized in _FALSE_FLAG_VALUES:
        return False
    return None


def default_in_dynamic(raw_flow_type, raw_status) -> bool:
    """按流程类型+状态算默认是否计入动态(与成本汇总筛选同规则)。"""
    return (
        display_flow_type_of(raw_flow_type) in DYNAMIC_FLOW_TYPES
        and status_text_of(raw_flow_type, raw_status) in DYNAMIC_STATUSES
    )


def is_hard_excluded(raw_flow_type, raw_status) -> bool:
    """D5: 流程状态是否属于「被打回/撤回」硬排除集(此时计入动态恒为否, 用户"是"覆盖也无效)。"""
    return (
        REJECTED_HARD_EXCLUDE
        and status_text_of(raw_flow_type, raw_status) in HARD_EXCLUDE_STATUSES
    )


def effective_in_dynamic(raw_flow_type, raw_status, override=None) -> bool:
    """有效值: 用户覆盖("是"/"否")优先, 否则按类型+状态算默认。空/None 覆盖视为无覆盖。

    D5: 被打回(Rejected)/撤回(Recalled)→ **硬排除**, 先于用户覆盖判断, 即便覆盖"是"也返回 False。"""
    if is_hard_excluded(raw_flow_type, raw_status):
        return False  # D5 财务正确: 被打回/撤回硬排除, 用户"是"覆盖也不计入
    parsed_override = parse_in_dynamic_override(override)
    if parsed_override is not None:
        return parsed_override
    return default_in_dynamic(raw_flow_type, raw_status)


def record_in_dynamic(rec) -> bool:
    """一条流程(Record)是否计入动态。覆盖值由 loader 在加载时存进 ``rec.derived[INCLUDE_IN_DYNAMIC_COL]``。"""
    derived = getattr(rec, "derived", None) or {}
    override = derived.get(INCLUDE_IN_DYNAMIC_COL)
    getter = getattr(rec, "get", None)
    ft = getter("flow_type") if getter else ""
    st = getter("status") if getter else ""
    return effective_in_dynamic(ft, st, override)


def include_in_dynamic_overrides(db) -> dict[int, str]:
    """``record_id`` → 用户对「是否计入动态」的手动覆盖值("是"/"否"); 无覆盖的不在表中。

    **全软件「是否计入动态」覆盖的唯一来源**(owner 2026-06-25 口径统一): 凡按 flow 字典(而非 Record)
    判定是否计入动态的地方(成本汇总 / 付款视角 / …), 都从这里取覆盖, 再喂给 :func:`effective_in_dynamic`,
    保证用户手动「是 / 否」**双向**覆盖处处一致生效、口径绝不分叉。Record 路径直接用 :func:`record_in_dynamic`
    (loader 已把覆盖塞进 ``rec.derived``)。覆盖键 = ``record_id``(由 ``schema.record_id_for_key`` 从
    ``record_key`` 算得)。
    """
    from costflow.db import CellStateDAO  # 延迟导入: 纯口径模块不在加载期耦合持久化层。

    out: dict[int, str] = {}
    try:
        for (rid, col), ov in CellStateDAO(db).all_overrides().items():
            if col == INCLUDE_IN_DYNAMIC_COL:
                out[int(rid)] = str(getattr(ov, "value", ov) or "")
    except Exception as e:  # pragma: no cover - defensive
        print(f"include_in_dynamic_overrides warning: {e}")
    return out


def display_flag(in_dynamic: bool) -> str:
    """展示文本: 计入=「是」, 不计入=「否」。

    owner 2026-06-24: 统一是/否、永不留空(推翻 2026-06-07「其他为空」旧规)。此前不计入显示空,
    致用户在科目视角把某流程改「否」后, 流程视角看到的是空而非「否」, 两视角口径不一致。改后与
    「无流程成本」行既有的是/否显示(presenter.build_off_process_rows)一致。纯展示, 不影响任何金额
    计算(计算走 record_in_dynamic / effective_in_dynamic)。
    """
    from costflow.services.i18n import t

    return t("common.yes" if in_dynamic else "common.no")

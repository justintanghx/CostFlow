"""无流程成本(off-process cost) → 虚拟流程合成。

软件成本数据全部来自 Lark/Ramp 线上流程; 但有些费用确实发生、却没走线上流程。「无流程成本」表
(``cloud_off_process_cost`` / ``OffProcessCostDAO``)让用户手动录入这些费用, 本模块把**每一行**合成为
一条虚拟流程 ``Record`` + 一条叶子 ``SplitRow`` 注入动态成本计算, 让 科目 / 供应商 / 费用类别 / 付款 /
工人名单 视角都把它算进去(owner 2026-06-16)。

字段映射(owner 指定): 项目名称→识别项目, 费用所属Cost Code→识别Cost Code, 费用金额→流程拆分金额,
费用事项+费用描述→流程详情, 收款单位→识别收款单位, 支付时间(8 位 YYYYMMDD)→流程编号(付款视角按它分月)。

要点:
* 项目/Cost Code/收款单位都是用户下拉单选 → ``recognized_*`` 直接赋值, **绕过模糊识别管线**。
* 默认 ``include_in_dynamic="是"``(用户可改"否"); 合成 Record 的 flow_type/status = Ramp → 默认计入动态。
* 这些行**不是流程数据**: 带 ``is_off_process`` 标记, 调用方据此把它们从 流程视角 / 合同匹配 /
  拆分缓存持久化 排除(它们每次刷新从 DAO 重建, 不写进 ``split_rows`` 表)。
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from typing import Any

from ..dynamic_cost import INCLUDE_IN_DYNAMIC_COL
from ..schema import COLUMN_KEYS, Record, record_id_for_key
from ..split_engine import SplitRow

#: 合成流程 record_key 前缀(绝不与 Lark/Ramp 的 ``request_no:``/``url:``/``fingerprint:`` 撞)。
OFF_PROCESS_KEY_PREFIX = "OFFPROC:"


def payment_id_for(off_process_cost_id: Any, idempotency_key: Any) -> str:
    """Return the stable UUID shared by the request revision key and server row."""
    parent = str(off_process_cost_id or "").strip()
    identity = str(idempotency_key or "").strip()
    if not parent or not identity:
        return ""
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"costflow:{parent}:{identity}"))


def record_key_for(off_id: Any) -> str:
    """无流程成本行 id → 稳定的合成流程 record_key。"""
    return OFF_PROCESS_KEY_PREFIX + str(off_id or "")


def is_off_process_key(record_key: Any) -> bool:
    return str(record_key or "").startswith(OFF_PROCESS_KEY_PREFIX)


def to_amount(value: Any) -> float:
    """费用金额自由文本 → float(去 $、千分位逗号、空白; 非数字按 0)。"""
    s = str(value or "").replace("$", "").replace(",", "").strip()
    if not s:
        return 0.0
    try:
        return float(s)
    except (TypeError, ValueError):
        return 0.0


def normalised_in_dynamic(value: Any) -> str:
    """规范化 ``include_in_dynamic``: 默认「是」, 明确的否定值为「否」。"""
    normalized = str(value or "").strip().casefold()
    return "否" if normalized in {"否", "no", "false", "0"} else "是"


def synth_detail(cost_item: Any, cost_desc: Any) -> str:
    """费用事项 + 费用描述 → 流程详情文本。"""
    return " ".join(p for p in (str(cost_item or "").strip(), str(cost_desc or "").strip()) if p)


def build_off_process_synthetics(
    rows: Sequence[Mapping[str, Any]],
) -> tuple[list[Record], list[SplitRow]]:
    """把 ``OffProcessCostDAO.list()`` 的行合成为 (虚拟 Records, 叶子 SplitRows)。

    每行一条 Record(flow_type/status=Ramp → 默认计入动态; request_no=支付时间)+ 一条 level-0 叶子
    SplitRow(recognized_* 直接赋值)。两者都带 off-process 标记。无副作用、纯函数, 便于单测。
    """
    records: list[Record] = []
    splits: list[SplitRow] = []
    for r in rows:
        off_id = str(r.get("id") or "").strip()
        if not off_id:
            continue
        rk = record_key_for(off_id)
        rid = record_id_for_key(rk)
        amount = to_amount(r.get("amount"))
        project_id = str(r.get("project_id") or "")
        project_name = str(r.get("project_name") or "")
        cost_code = str(r.get("cost_code") or "")
        vendor_id = str(r.get("vendor_id") or "")
        payee = str(r.get("payee") or "")
        pay_date = str(r.get("pay_date") or "").strip()
        inc = normalised_in_dynamic(r.get("include_in_dynamic"))
        detail = synth_detail(r.get("cost_item"), r.get("cost_desc"))

        eff = {k: "" for k in COLUMN_KEYS}
        eff.update(
            {
                "flow_type": "Ramp",
                "status": "Ramp",
                "request_no": pay_date,  # 付款视角按它(前 8 位 YYYYMMDD)分月
                "desc_details": detail,
                "payee": payee,
                "amount": f"{amount}",
                "sw_split_amount": f"{amount}",
                "sw_cost_code": cost_code,
            }
        )
        derived = {
            "recognized_project_id": project_id,
            "recognized_project_name": project_name,
            "recognized_project_state": "user",
            "recognized_vendor_id": vendor_id,
            "recognized_vendor_name": payee,
            "recognized_vendor_state": "user",
            INCLUDE_IN_DYNAMIC_COL: inc,
            "is_off_process": True,
            "off_process_id": off_id,
        }
        records.append(
            Record(
                record_id=rid,
                excel_row=-1,
                raw=dict(eff),
                effective=dict(eff),
                record_key=rk,
                derived=derived,
            )
        )
        splits.append(
            SplitRow(
                row_id=rk + "-L0",
                record_id=rid,
                parent_row_id=None,
                level=0,
                sort_order=0,
                project_name=project_name,
                cost_code=cost_code,
                split_amount=amount,
                split_basis="无流程成本",
                is_user_modified=True,
                recognized_project_id=project_id,
                recognized_project_state="user",
                recognized_project_name=project_name,
                recognized_cost_code=cost_code,
                recognized_cost_code_state="user",
                is_off_process=True,
            )
        )
    return records, splits

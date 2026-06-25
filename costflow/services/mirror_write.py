"""同步重做 集中写入闸 (gated mirror upsert) —— 没变就不写、不入队、不重盖时间章。

# 大白话(根治"重导=全新")
每次"导入同一份 Excel"或"开机重算"都会把成百上千行合同/项目/供应商往本地镜像表**重写一遍**。
旧逻辑 ``ON CONFLICT DO UPDATE`` 无条件 ``updated_at=now、revision+1`` —— **即使每个字段一模一样**。
这一写就触发 outbox 触发器入队 → 推上云 → 别机再整批拉回 → 再全量重拆 …… 死循环卡顿 + 浪费流量
(owner 实库取证: 2 周前的合同台账被一次次重新打"新"标签)。

本闸 = 写库**之前**先比一次: 若这次要写的"业务列结果"与库里现有行**逐列相同**(含 ``is_deleted`` 状态),
就**早返、一个字节都不写** → 不触发器、不入队、不重盖时间 → 静默。只有真有字段变了才走原 DAO 的写。

# 为什么用"逐列直接比"而不是"存一个 content_hash 列比"
存哈希要求**每条写路径**(含 ``soft_delete``/``set_remark`` 等)都同步维护那个哈希列, 漏一条就会让
哈希过期 → **误判 no-op 跳过真改动**(违背 owner 铁律"绝不静默丢")。逐列直接比对"现有行 vs 即将写入
的结果行", 不依赖任何别处维护的状态, **永远正确**。``content_hash`` 列(S0 建)仍按规范编码顺手写入,
供 ``tests/test_gated_upsert_guard.py`` 守卫 + 将来服务器侧"自水位线起的变更"(S6)/诊断用, 但**不参与
跳过判定**。

# 红线
闸只在"结果行与现有行逐列全等"时跳过 → **跳过 = 这次写本就是空操作**, 不可能丢任何真实改动;
写 = 与旧逻辑逐字节相同(多带一个 content_hash)。故财务数字按构造不变。flag=COSTFLOW_GATED_UPSERT。
"""

from __future__ import annotations

import hashlib
import json
import os
from typing import Any, Dict, Optional, Sequence

#: S2 集中写入闸总开关。开(默认)= no-op 写被早返跳过; 置 ``COSTFLOW_GATED_UPSERT=0`` 反向回到
#: "每次都写"老行为(零数据变, 仅退化为旧的 churn), 供出问题时一键回退。
GATED_UPSERT = os.environ.get("COSTFLOW_GATED_UPSERT", "1") != "0"

#: 同步元数据列 —— 不纳入"业务内容是否变了"的比较(它们本就该随写变, 不代表内容变)。
META_COLS = frozenset(
    {
        "updated_at",
        "revision",
        "created_at",
        "deleted_at",
        "content_hash",
        "imported_at",
        "last_pull",
        "synced_at",
    }
)


def content_hash(values: Dict[str, Any]) -> str:
    """业务列 → 规范 JSON → sha256。与 ``source_sync._encode`` 同源口径(排序键 + 紧凑分隔 + ``default=str``)。

    仅用于顺手写入 ``content_hash`` 列(守卫/未来服务器侧增量), **不参与跳过判定**(判定走 :func:`is_noop`)。"""
    raw = json.dumps(
        values, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str
    ).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _val_eq(a: Any, b: Any) -> bool:
    """健壮相等(同 ``sync_engine._val_eq`` 口径, 防类型差误判)。

    两边皆 None 相等; 仅一边 None 不等; **都是真数值**(int/float, 排除 bool)才按数值比
    (消 PostgREST/SQLite 的 int 40000 vs float 40000.0 假不等); 否则按**文本精确比**(数值型文本
    '00' vs '0'、'5.0' vs '5' 绝不被强转判等而静默丢真实编辑)。"""
    if a is None and b is None:
        return True
    if a is None or b is None:
        return False
    a_num = isinstance(a, (int, float)) and not isinstance(a, bool)
    b_num = isinstance(b, (int, float)) and not isinstance(b, bool)
    if a_num and b_num:
        return float(a) == float(b)
    return str(a) == str(b)


def is_noop(existing: Optional[Any], resulting: Dict[str, Any]) -> bool:
    """库里现有行 ``existing``(sqlite Row / dict / None)与即将写入的业务列结果 ``resulting`` 是否**逐列相同**。

    - ``existing is None``(行不存在)→ 非 no-op(要插入)→ 返回 False。
    - ``resulting`` 必须含本次写会落地的**全部业务列**(含 ``is_deleted``);"保留现值"的列(如 keep_raw 的
      raw_json)由调用方在传入前剔除(不放进 ``resulting`` 即不参与比较 → 该列保持原样, 语义正确)。
    - 任一业务列不等 → 非 no-op → 必须写。全部相等 → no-op → 可跳过整个写。"""
    if existing is None:
        return False
    try:
        keys = set(existing.keys())  # sqlite Row
    except AttributeError:
        keys = set(existing) if isinstance(existing, dict) else set()
    for col, val in resulting.items():
        if col in META_COLS:
            continue  # 防御: 调用方误塞元数据列也不让它影响判定
        cur = existing[col] if col in keys else None
        if not _val_eq(cur, val):
            return False
    return True


def evaluate_upsert(
    db,
    table: str,
    where_sql: str,
    key_vals: Sequence[Any],
    resulting: Dict[str, Any],
) -> tuple[bool, str]:
    """读现有行, 判断这次 upsert 是否 no-op。返回 ``(可跳过?, 本次内容指纹)``。

    - 可跳过 = ``GATED_UPSERT`` 开 **且** 现有行与 ``resulting`` 逐列相同。flag 关 → 永远 (False, hash)。
    - 指纹 = ``content_hash(resulting)``, 供调用方写入 ``content_hash`` 列(顺手, 不影响判定)。
    - ``where_sql`` 是参数化片段(如 ``"org_id=? AND id=?"``), 表/列名来自固定 DAO 调用方(非用户输入)。"""
    chash = content_hash(resulting)
    if not GATED_UPSERT:
        return (False, chash)
    try:
        existing = db.fetchone(
            f"SELECT * FROM {table} WHERE {where_sql}",  # noqa: S608 — 表/where 来自固定 DAO 调用方
            tuple(key_vals),
        )
    except Exception:  # noqa: BLE001 — 读不到现有行就当作要写(保守, 绝不因读失败漏写真改动)
        return (False, chash)
    return (is_noop(existing, resulting), chash)


def bulk_set_unchanged(
    conn,
    table: str,
    org_id: str,
    key_col: str,
    incoming_by_key: Dict[str, Dict[str, Any]],
    content_cols: Sequence[str],
) -> bool:
    """整批替换闸(replace_projects/replace_vendors 用): 现有 **active** 行集合与传入集合是否**完全一致**。

    一致 = ① 键集相同(没增没删) **且** ② 每个键的 ``content_cols`` 逐列相同。
    一致 → 返回 True, 调用方可**整个跳过** DELETE+reinsert(没人改, 几百行不重盖 → 零 churn)。
    任一增删 / 任一行内容变 → False, 走原整批替换。

    ``content_cols`` 是**真实数据列**, 由调用方指定(故意**不含** import_batch_id/source_file_hash 等
    每次导入都变的"导入凭证"列 —— 否则同一份 Excel 重导也会因换了批次号被判成"变了"而白白重盖)。
    ``incoming_by_key[key]`` 必须含 ``content_cols`` 的全部列(本次会写入的结果值)。

    ``GATED_UPSERT`` 关 → 直接返回 False(永不跳过, 回退老的每次都重插)。"""
    if not GATED_UPSERT:
        return False
    cols_sql = ", ".join([key_col] + list(content_cols))
    existing: Dict[str, Any] = {}
    for r in conn.execute(
        f"SELECT {cols_sql} FROM {table} "  # noqa: S608 — 表/列名来自固定 DAO 调用方
        f"WHERE org_id=? AND COALESCE(is_deleted,0)=0",
        (org_id,),
    ):
        existing[str(r[key_col])] = r
    if set(existing) != set(incoming_by_key):
        return False  # 增 / 删了行 → 必须走整批替换
    for k, biz in incoming_by_key.items():
        row = existing[k]
        for col in content_cols:
            if not _val_eq(row[col], biz.get(col)):
                return False  # 某行某列变了 → 必须重写
    return True


__all__ = [
    "GATED_UPSERT",
    "META_COLS",
    "content_hash",
    "is_noop",
    "evaluate_upsert",
    "bulk_set_unchanged",
]

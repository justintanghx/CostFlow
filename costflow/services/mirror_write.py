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

    仅用于顺手写入 ``content_hash`` 列(守卫/未来服务器侧增量), **不参与跳过判定**(判定走 :func:`is_noop`)。
    (S2 遗留口径; H1 起写入闸/同步层统一改用 :func:`row_hash`, 见下。)"""
    raw = json.dumps(
        values, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str
    ).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


# ===========================================================================
# H0 哈希统一地基(2026-06-26 owner 拍板 D2/D3/D4): 业务列**代码派生** + 统一 row_hash 规范哈希。
# 供 H1 写入闸(算哈希比) + H2 同步层(WHERE content_hash<>上次, 一条 SQL 判 4 万行) + S6 Realtime 共用。
# ===========================================================================

#: 全表通用「非业务列」。主键由调用方传 ``key_cols``; 这里 = 同步元数据(META_COLS) + org 分区键 +
#: **导入凭证**(source_file_hash/import_batch_id 每次导入都变、不代表内容变 → 不纳入, 否则换批次号=假变)。
#: ``is_deleted`` **不**在此 —— 它是业务状态(活/删), 须让指纹变(重导复活软删行、删除经同步传播)。
_NON_BUSINESS_COMMON = set(META_COLS) | {"org_id", "source_file_hash", "import_batch_id"}

#: 个别表额外的「非业务列」(控制标志 / 身份引用 / 结构, 非内容)。**人只维护这份小而稳的排除集**;
#: 其余列由 :func:`business_cols` 自动枚举。新列冒出 → CI 守卫(tests/test_row_hash_guard.py)报红让人分类。
_NON_BUSINESS_PER_TABLE: Dict[str, frozenset] = {
    # split_rows: 自动派生表(非标准镜像)。row_id=主键(key_cols); record_id/record_key/parent_row_id =
    # 「属于哪条流程/父行」的身份与结构; is_user_modified = 控制标志 —— 都非内容。
    "split_rows": frozenset({"record_id", "record_key", "parent_row_id", "is_user_modified"}),
}


def business_cols(db, table: str, key_cols: Sequence[str] = ()) -> list:
    """**代码派生**某镜像表的业务列(参与内容指纹的列)= 全部列 − 主键 − 非业务列(元数据/凭证/控制标志)。

    owner D2: 业务列靠机器枚举、不靠人穷举(人易漏); 人只维护小而稳的排除集(``_NON_BUSINESS_*``)。
    返回**排序**列表(确定性, 与 :func:`row_hash` 键序一致)。新列冒出 → CI 守卫报红让人分类(业务/元数据)。"""
    exclude = set(key_cols) | _NON_BUSINESS_COMMON | _NON_BUSINESS_PER_TABLE.get(table, frozenset())
    return sorted(c for c in db._table_columns(table) if c not in exclude)


#: 单元分隔符(同 ``schema.stable_hex_id``): 防 ``"a"+"b"`` 与 ``"ab"`` 拼接撞。
_UNIT_SEP = "\x1f"


def _norm_value(v: Any) -> str:
    """单值规范化 —— 与 :func:`_val_eq` 的**同类型相等语义对齐**(row_hash(A)==row_hash(B) ⟺ 各列 _val_eq, 同类型时)。

    - ``None`` → ``'\\x00N'``(含 null 字节, 与任何真实字符串区分: None≠"")。
    - ``bool`` → ``str(v)`` ("True"/"False", 同 _val_eq 把 bool 当文本)。
    - 真数值(int/float, 非 bool) → ``'\\x00#'+repr(float(v))``: 故 ``6200`` 与 ``6200.0`` 同哈希(消类型差假变)。
    - 其余文本 → **原样** ``str(v)``: 故 ``'00'≠'0'``、``'6200'≠'6200.0'`` —— 数值型文本绝不被强转判等
      (否则**静默丢**用户真实编辑, 违 owner 铁律)。
    跨「真数值 vs 数值型文本」(如 6200.0 vs "6200.0")row_hash 比 _val_eq **更严**(判不同)→ 只会多写不会漏判,
    安全; H1 写入闸两边都从 Python 入参算哈希(类型一致)故无此跨型情形, 真库 oracle 兜底验证。"""
    if v is None:
        return "\x00N"
    if isinstance(v, bool):
        return str(v)
    if isinstance(v, (int, float)):
        return "\x00#" + repr(float(v))
    return str(v)


def row_hash(values: Dict[str, Any]) -> str:
    """对**业务列字典** ``values``(调用方已投影到业务列)算 sha256 内容指纹 —— 哈希统一方案的核心。

    键排序 + ``\\x1f`` 分隔 + 每值 :func:`_norm_value` 规范化 → **各机同内容必同哈希**(确定性·跨机一致)。
    "写入时算一次、随行走、收端不重算" → 同步层比两个存好的哈希即可判变(4 万行一条 SQL, 不逐行)。"""
    parts: list = []
    for col in sorted(values):
        parts.append(col)
        parts.append(_norm_value(values[col]))
    return hashlib.sha256(_UNIT_SEP.join(parts).encode("utf-8")).hexdigest()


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

    H1(哈希统一·2026-06-26): **指纹**改用 :func:`row_hash`(统一口径, 供 H2 同步层 + Realtime 用);
    **判定仍用逐列 :func:`is_noop`**(逐列 _val_eq 成对比较)。为何判定不也用 row_hash: row_hash 是逐值
    规范化, 对"真数值 vs 数值型文本"跨型列(如 off_process.amount 列 TEXT 亲和、存 '1000.0' 而入参是 float
    1000.0)会判不同 → 误重写 churn; 而 is_noop 的成对 _val_eq 有 str 兜底正确判等(且对纯文本码 '00'≠'0'
    仍精确, 不会静默丢)。逐值哈希无法兼顾这两点 → 判定必须成对比较。S2 真库 oracle 已证 is_noop 字节一致。
    - 可跳过 = ``GATED_UPSERT`` 开 且 现有行与 resulting 逐列相同(``is_noop``)。flag 关 → 永远 (False, hash)。
    - 指纹 = ``row_hash(业务列, 排除 META_COLS)`` 存入 content_hash 列(顺手, 不参与判定; 供 H2/Realtime)。
    - ``where_sql`` 是参数化片段(如 ``"org_id=? AND id=?"``), 表/列名来自固定 DAO 调用方(非用户输入)。"""
    biz = {k: v for k, v in resulting.items() if k not in META_COLS}
    chash = row_hash(biz)  # 规范内容指纹(统一口径), 存 content_hash 列供 H2 同步层判变 + S6 Realtime 广播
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
    "business_cols",
    "row_hash",
]

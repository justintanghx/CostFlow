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

#: H2 content_hash 体检守卫的**自动运行**开关(默认开 —— 每会话首次成功同步时在后台同步线程跑一次全表重算对账,
#: 把 content_hash 归一到权威可重算口径, 解锁 H3 Realtime/同步集合判)。只读+只改 content_hash 元数据列(财务零
#: 影响、suppress_outbox 不入队); 实测 4.8 万行 ~2s, 修复分批提交(不长锁); 置 ``COSTFLOW_HASH_HEALTHCHECK=0`` 关。
HASH_HEALTHCHECK = os.environ.get("COSTFLOW_HASH_HEALTHCHECK", "1") != "0"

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
        "sync_dirty",
        "server_updated_at",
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
    # cell_state(S5 迁镜像): 主键 (record_id, column); 业务内容只有 ``value``。``source``(user/refresh 来源)
    # 与 ``is_user_modified``(业务覆盖标记, 非同步 dirty)非内容, 排除 → 内容指纹只随真实值变。
    "cell_state": frozenset({"source", "is_user_modified"}),
}


#: ===========================================================================
#: S2 收尾(#50)结构守卫 —— 每张镜像表的写路径必须**有明确归类**: 要么已经集中闸(``_GATED_TABLES``),
#: 要么**显式登记为暂缓**(``GATE_DEFERRED``, 附一句话原因)。新镜像表冒出而**未归类** → CI 守卫
#: (tests/test_gated_upsert_guard.py::test_every_mirror_table_is_classified)报红, 逼人当场决定接不接闸 ——
#: 防"加了张高 churn 表却忘接闸"重演 owner 当初的同步积压卡顿。两集合互斥, 并集 == 全部镜像表。
#: ===========================================================================

#: 写路径已走 :func:`evaluate_upsert`(逐行)或 :func:`bulk_set_unchanged`(整批)的镜像表 —— 各有
#: tests/test_gated_upsert_guard.py 里的**运行时 no-op 守卫**证实"内容全等重导真的不重盖/不入队"。
_GATED_TABLES: frozenset = frozenset(
    {
        "cloud_contract_ledger",  # ContractLedgerDAO.upsert_contract (evaluate_upsert)
        "cloud_contract_ledger_lines",  # ContractLedgerDAO.upsert_line (evaluate_upsert)
        "cloud_worker_master",  # WorkerRosterDAO.upsert (evaluate_upsert)
        "cloud_off_process_cost",  # OffProcessCostDAO.upsert (evaluate_upsert)
        "cloud_cost_code_overrides",  # CostCodeOverrideDAO.upsert (evaluate_upsert, #50 批1)
        "cloud_filter_synonyms",  # FilterSynonymDAO.upsert (evaluate_upsert, #50 批2)
        "cloud_contract_row_overrides",  # ContractRowOverrideDAO.set (evaluate_upsert, #50 批3)
        # 服务层手动 audit+enqueue 写: 接闸只跳 mirror 写+enqueue, 审计照旧不变(no-op 仍审计, 不回退覆盖)。
        "cloud_project_cost_overrides",  # ProjectProfileService._upsert_override (evaluate_upsert, #50 批4)
        "cloud_user_column_preferences",  # ColumnPreferenceService.set_view_preferences (evaluate_upsert, #50 批5; 无审计)
        "cloud_custom_columns",  # CustomColumnService.add_column (evaluate_upsert, #50 批6; 保留审计)
        "cloud_user_project_permissions",  # PermissionService.set_project_permission (evaluate_upsert, #50 批7; 保留审计)
        "cloud_project_mapping",  # ProjectMappingService._upsert_mapping (evaluate_upsert, #50 批8; 无独立审计, no-op 整体早返)
        "cloud_permission_rules",  # PermissionService.set_permission_rule (evaluate_upsert, #50 批9; lookup→UPDATE/INSERT, 保留审计)
        "cloud_project_master",  # MasterDataMirrorDAO.replace_projects (bulk_set_unchanged)
        "cloud_vendor_master",  # MasterDataMirrorDAO.replace_vendors (bulk_set_unchanged)
    }
)

#: 暂未接闸的镜像表 + **一句话原因**(#50 低优 tail —— 按 churn 价值逐批接, 不在一长 turn 仓促全改完
#: 27 张财务写路径)。多为"单格手改"(一次一写即真改, 闸跳过的机会少 → 接闸边际价值低)或"非标准写形"
#: (整批替换 / 拉落地 / 自动派生 —— 不是 upsert 闸适用的形)。接一张就把它从这里挪进 ``_GATED_TABLES``。
#: ★分三类待办(不是单纯"低优", 是接法不同):
#:   (a) **服务层手动 audit+enqueue** 写路径(project_views.py / permissions.py / editing.py): 这些不靠
#:       outbox 触发器, 而是写后手动 ``sync_queue.enqueue(...)`` + ``audit.append(...)``。接法已定(见 #50 批4
#:       project_cost_overrides 范本): **no-op 只跳 mirror 写+enqueue, 审计照旧不变**(本就每次编辑都审计含
#:       no-op, 零审计覆盖回退、守 owner 审计铁律)。下列 (a) 表仅剩**机械接入**(逐个 + 多写点统一), 非决策。
#:   (b) **非 upsert 写形**: cost_code_dict 父子级联多 INSERT / budget·snapshot·report 整批或整条写 /
#:       split_rows·cell_state 派生表 —— 不是"逐行 upsert"闸适用的形, 各需专门处理。
#:   (c) **无本地写路径**: 表存在于 schema/MIRROR_ENTITIES 但本地无任何 INSERT/UPDATE/upsert(功能已去除,
#:       仅 sync pull 落地)→ 本地零 churn、**无 upsert 调用点可接闸**, 永久留此(不是"待接", 是"无可接")。
#: 高 churn 表(合同/明细/项目/供应商/工人/无流程成本)早已接闸, 故下列暂缓**不影响**当初的卡顿根治。
GATE_DEFERRED: Dict[str, str] = {
    "cloud_rescue_requests": "(b)local rescue workflow; request/status rows are stateful and manually enqueued, not normal row upsert gate",
    "cloud_project_profile": "(a)服务层(editing+project_views 2 处写)手动 audit+enqueue, 多写点待统一接",
    "cloud_vendor_mapping": "(c)无本地写路径(映射逻辑已去除, 收款单位改取 per-flow recognized_vendor, 见 analysis_views._vendor_for_flow)→ 仅 sync pull 落地, 本地零 churn, 无 upsert 调用点可接闸",
    "cloud_cost_code_dict": "(b)科目释义 upsert 含父子级联多 INSERT, 非单 upsert 形, 需专门处理",
    "cloud_custom_cell_values": "(a)editing.py 3 处写手动 enqueue, 接闸需统一 + no-op 审计语义",
    "ai_cost_analysis": "(b)状态机整条写(applied/discarded)+ 手动 _enqueue, 非重导重写形",
    "cloud_project_budget_versions": "(b)预算版本整批写(随预算导入), 非单格重导",
    "cloud_project_budget_tabs": "(b)预算页签整批写, 非单格重导",
    "cloud_budget_import_batches": "(b)预算导入批次, 每次导入本就是新批",
    "cloud_budget_rows": "(b)预算行整批写(随版本), 非单格重导",
    "cloud_cost_snapshots": "(b)成本拍照整条写, 每次拍照本就是新内容",
    "cloud_report_versions": "(b)成本报告版本整条写, 每次本就是新内容",
    "split_rows": "(b)自动派生表, 走 replace_for_record 全表替换 + 触发器只对手改行入队(非 upsert 闸形)",
    "cell_state": "(b)S5 迁镜像(flag); 走 CellStateDAO.upsert 单调钳制 + 触发器只对手改格入队(非 upsert 闸形)",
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


# ===========================================================================
# H2 哈希统一·可重算口径(2026-06-26): content_hash 须能**从 DB 行重算**(体检守卫 / 同步集合判 / Realtime)。
# 各 DAO 的写 payload(``resulting``)是为 no-op 逐列比裁剪的, 与实存行**列集/类型不一一对应**(off_process
# 省 is_deleted、contract 省写 raw_json='' 而非默认…)→ 从 resulting 算的写时哈希**不保证可重算**。故**权威口径
# = 从 DB 行按 business_cols 投影算**(:func:`content_hash_for_db_row`), 由体检守卫 :func:`verify_content_hash`
# 维护(规范化各行 content_hash = 重算值)。写时 evaluate_upsert 仍存 H1 best-effort 哈希(顺手, 体检会归一)。
# 数值列按列亲和归一(amount 写入 '1500' 文本 vs 读回 1500.0 数值同哈希); TEXT 列不归一(保 '0030'≠30)。
# ===========================================================================


def _key_cols_for(table: str) -> tuple:
    """某镜像表主键列(business_cols 排除用)。惰性查 MIRROR_ENTITIES(免改 evaluate_upsert 签名/调用方)。"""
    try:
        from costflow.services.sync_engine import MIRROR_ENTITIES

        for m in MIRROR_ENTITIES.values():
            if getattr(m, "table", None) == table:
                return tuple(getattr(m, "key_cols", ()) or ())
    except Exception:  # noqa: BLE001 — 取不到注册表 → 退化为不排除额外主键(business_cols 仍排 META/org 等)
        pass
    return ()


def _row_keys(row: Any) -> set:
    """sqlite Row / dict / None → 列名集合。"""
    if row is None:
        return set()
    try:
        return set(row.keys())
    except AttributeError:
        return set(row) if isinstance(row, dict) else set()


def _numeric_business_cols(db, table: str) -> set:
    """该表里**数值亲和**(INTEGER/REAL/NUMERIC)的列。写时入参常是字符串(如 amount='1500'), DB 按列亲和
    存成数值(1500.0); 哈希要可重算就得把数值列的值在两侧都归一成数(否则 '1500'(文本)≠1500.0(数值))。
    TEXT/BLOB 亲和列**不归一**(保住 '0030'≠30、数值型文本码不被强转, 同 :func:`_norm_value` 立场)。"""
    nums: set = set()
    try:
        for r in db.fetchall(f"PRAGMA table_info({table})"):  # noqa: S608 — table 来自固定注册表
            t = str((r["type"] if "type" in _row_keys(r) else "") or "").upper()
            if "CHAR" in t or "CLOB" in t or "TEXT" in t or "BLOB" in t or t == "":
                continue  # TEXT / BLOB / NONE 亲和 → 不强转
            nums.add(r["name"])  # INT / REAL / NUMERIC 亲和 → 数值列
    except Exception:  # noqa: BLE001 — 取不到 schema → 当作都不归一(退化, 至少确定性)
        pass
    return nums


def _coerce_num(v: Any) -> Any:
    """数值列的值归一: bool/int/float/数字文本 → float(与 DB 存储后读回同型); 非数字文本 → 原样
    (SQLite 把非数字文本存进数值列时按 TEXT 存, 故保持原样亦与读回一致)。"""
    if v is None:
        return None
    if isinstance(v, bool):
        return float(v)
    if isinstance(v, (int, float)):
        return float(v)
    try:
        return float(str(v).strip())
    except (TypeError, ValueError):
        return v


def _hash_row_cached(cols: Sequence[str], nums: set, row: Any) -> str:
    """用**预算好的** business_cols(``cols``)+ 数值列集(``nums``)对一行算权威指纹 —— 体检守卫批量循环走它,
    每表只取一次 schema(免逐行 PRAGMA, 4.8 万行 12s→<2s)。缺列取 None(同新行默认/重算口径)。"""
    keys = _row_keys(row)
    return row_hash(
        {c: (_coerce_num(row[c]) if c in nums else (row[c] if c in keys else None)) for c in cols}
    )


def content_hash_for_db_row(db, table: str, db_row: Any) -> str:
    """从一条 **DB 行**(含全列)按 business_cols 投影算**权威·可重算**内容指纹 —— 体检守卫/同步集合判/Realtime 用。

    口径 = ``row_hash(business_cols 投影 of DB 行, 数值列按列亲和归一)``。同一行确定性(跨机/跨次同行同哈希);
    数值列归一使 '1500'(文本)与 1500.0(数值)同哈希, TEXT 列不归一(保 '0030'≠30)。这是 content_hash 的
    **权威口径**(写时 H1 best-effort 哈希由体检守卫归一到此)。单行便利 API; 批量请走 :func:`_hash_row_cached`。"""
    cols = business_cols(db, table, _key_cols_for(table))
    nums = _numeric_business_cols(db, table)
    return _hash_row_cached(cols, nums, db_row)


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
    - 指纹 = ``row_hash(业务列, 排除 META_COLS)`` 存入 content_hash 列(顺手 best-effort, 不参与判定)。
      **权威·可重算指纹**由 H2 体检守卫 :func:`verify_content_hash` 按 DB 行(:func:`content_hash_for_db_row`)
      规范化维护(各 DAO 的 resulting 列集/类型与实存行不一一对应, 故写时只 best-effort, 收端口径以 DB 行为准)。
    - ``where_sql`` 是参数化片段(如 ``"org_id=? AND id=?"``), 表/列名来自固定 DAO 调用方(非用户输入)。"""
    biz = {k: v for k, v in resulting.items() if k not in META_COLS}
    chash = row_hash(
        biz
    )  # H1 写时best-effort指纹(顺手存); **权威可重算指纹由 H2 体检守卫按 DB 行规范化**(下)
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


def verify_content_hash(
    db, *, repair: bool = True, tables: Optional[Sequence[str]] = None
) -> Dict[str, int]:
    """H2 体检守卫: 逐镜像表逐行用 business_cols 投影重算 content_hash 与存的比, 不一致则(可选)修+计数+报警。

    让 content_hash "永不过期"可信(owner D3): 任何写路径漏更新哈希 / H1 旧口径残留 → 这里重算对账修正,
    解锁 H2 同步集合判 + H3 Realtime。**只读 + 只改 content_hash 元数据列**(``suppress_outbox`` 不入队,
    不动 updated_at/revision)→ **财务零影响、不连累同步**。``repair=False`` = 仅体检报数(诊断)。
    ``tables`` 缺省 = 全部 MIRROR_ENTITIES 镜像表。返回 ``{checked, mismatched, repaired, errors}``。
    用 ``rowid`` 定位修复行(免组装各表主键); WITHOUT ROWID 表会落入 errors(降级不崩)。"""
    try:
        from costflow.services.sync_engine import MIRROR_ENTITIES

        table_list = (
            list(tables)
            if tables is not None
            else sorted({m.table for m in MIRROR_ENTITIES.values()})
        )
    except Exception:  # noqa: BLE001 — 取不到注册表 → 没东西可查
        return {"checked": 0, "mismatched": 0, "repaired": 0, "errors": 1}
    result = {"checked": 0, "mismatched": 0, "repaired": 0, "errors": 0}
    fixes: list = []  # (table, rowid, new_hash)
    for table in table_list:
        try:
            rows = db.fetchall(f"SELECT rowid AS _hc_rid, * FROM {table}")  # noqa: S608 — table 来自固定注册表
            cols = business_cols(
                db, table, _key_cols_for(table)
            )  # 每表只取一次 schema(免逐行 PRAGMA)
            nums = _numeric_business_cols(db, table)
        except Exception:  # noqa: BLE001 — 单表读失败(无表/WITHOUT ROWID)→ 计 error, 不连累其余
            result["errors"] += 1
            continue
        for row in rows:
            result["checked"] += 1
            try:
                want = _hash_row_cached(cols, nums, row)
            except Exception:  # noqa: BLE001
                result["errors"] += 1
                continue
            cur = row["content_hash"] if "content_hash" in _row_keys(row) else None
            if str(cur or "") != want:
                result["mismatched"] += 1
                if repair:
                    fixes.append((table, row["_hc_rid"], want))
    if repair and fixes:
        # 分批提交(每批 ~1000)→ 首跑归一几万行也不长锁写, 不饿死别机/UI。
        for i in range(0, len(fixes), 1000):
            batch = fixes[i : i + 1000]
            try:
                with db.transaction(suppress_outbox=True) as conn:
                    for table, rid, want in batch:
                        conn.execute(
                            f"UPDATE {table} SET content_hash=? WHERE rowid=?",  # noqa: S608 — table 来自固定注册表
                            (want, rid),
                        )
                result["repaired"] += len(batch)
            except Exception:  # noqa: BLE001 — 某批失败 → 计 error, 其余批照修(体检尽力)
                result["errors"] += 1
    if result["mismatched"]:
        try:  # 报警: content_hash 过期意味着写路径漏维护 → 落可查日志, 引起注意。
            from costflow.services.error_guard import log_exception

            tail = f"(已修 {result['repaired']})" if repair else "(未修, 诊断模式)"
            log_exception(
                RuntimeError(f"content_hash 体检发现 {result['mismatched']} 行指纹过期{tail}"),
                context="hash healthcheck",
            )
        except Exception:  # noqa: BLE001 — 报警失败不连累体检结果
            pass
    return result


__all__ = [
    "GATED_UPSERT",
    "HASH_HEALTHCHECK",
    "GATE_DEFERRED",
    "META_COLS",
    "content_hash",
    "is_noop",
    "evaluate_upsert",
    "bulk_set_unchanged",
    "business_cols",
    "row_hash",
    "content_hash_for_db_row",
    "verify_content_hash",
]

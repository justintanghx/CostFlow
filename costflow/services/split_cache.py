"""Persistent split-row cache (Phase 1.5).

Problem the cache solves
------------------------

The Lark&Ramp_total workbook has ~70k rows. Running ``SplitEngine.auto_split``
on every record at app start takes 60-180 s — enough to make every launch feel
broken. The cache stores the resulting ``SplitRow`` tree in SQLite keyed by a
content fingerprint of the workbook (mtime + size + sha1 of the first 1 MB).

Lifecycle
---------

1.  After the loader produces ``Records``, the main window calls
    ``SplitCacheService.is_fresh(excel_path)``.
2.  Fresh → ``load_all()`` returns the persisted rows and we hydrate the
    engine in O(N) without re-running classification.
3.  Stale (or no entry) → run ``SplitPrecomputeWorker`` which loops
    ``engine.auto_split(rec)`` with a progress signal, then ``store_all()`` to
    persist the new tree. Subsequent restarts hit case 2.

The fingerprint deliberately uses the first 1 MB sha1 rather than the whole
file: the typical XLSM is 80-120 MB, so a full hash adds 1-2 s to every check
for negligible robustness gain (mtime + size already make accidental collisions
astronomically unlikely).
"""

from __future__ import annotations

import hashlib
import logging
import os
import time
from dataclasses import dataclass
from typing import Dict, Iterable, List, Optional, Sequence

from ..db import Database, SplitCacheMetaDAO, SplitRowDAO
from ..schema import record_id_for_key
from ..split_engine import SplitEngine, SplitRow


log = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Fingerprint
# ---------------------------------------------------------------------------

_FINGERPRINT_PREFIX_BYTES = 1 * 1024 * 1024  # 1 MB
# Bump this whenever auto_split's output can change so the cache invalidates and
# rebuilds. v2: 1C rewrite (keep duplicate cost codes, 流程详情-ordered multi-project
# pairing) AND fixes legacy caches whose record_ids were keyed to an older import's
# row numbering and mis-attached splits to the wrong flow rows.
# v3: record_id is now a globally-unique hash of record_key (was source_row, which
# drifted on re-import and collided across sources) — rebuild so the persisted
# split tree is re-keyed to the new ids.
# v4: 二级行项目名改用 L1(sw_project_addr) 的干净名字，去掉 desc_details 的
# "N days at <项目>" 措辞（"6 days at 1585" → "1585"），修复显示与项目筛选误隐藏。
# v5: 二级行金额修复 (Phase B)——天+小时混合按 8h/天 合并、个工作日/half day、
# 回退解析 Reason、"/"分隔；D 类(源无每项目拆分)平均分并标红 amount_assumed_average。
# v6: 拆分金额依据合并为 3 类显示(分析计算/平均/人工)，重算刷新已存的 basis 文案。
# v7: 金额引擎 Phase B v2——按门牌号(door#)配对各项目金额而非按位置，修复 5 类 bug
# (每小时费率/换行斜杠行、"A&B"/"A/B"一段多项目、百分比、明细总额≠流程额标红、
# 重复项目与顺序错配)；无每项目数据时平均分+标红。
# v8: 1C-2 每行项目识别——auto_split 对二级行/无需拆分行写入 recognized_project_id/
# state/name；并去掉 master_rev 触发重拆(主数据变化不再重拆，识别冻结)。+1 让现有
# 库重算一次把识别填上。
# v9: 识别规则修正(#3)——有子项目的项目按家族折叠识别到父项目(不再误标多义)。识别
# 已冻结，故 +1 让现有库重算一次把按新规则的识别重新写上。
# v10: 方案甲 统一拆分模型——auto_split 改为嵌套 流程行→拆分项目行(每项目)→拆分科目行
# (每科目); 取数叶子=无子行的行。+1 让现有库把 26k 自动行重算成新嵌套结构。
# 迁移说明: 重算只清自动行(_DELETE_AUTO_ROWS_SQL 安全阀保留用户编辑行)，故用户编辑行
# 不丢; 旧扁平形态的用户行(项目行带成本码、无科目行)在新模型里等价于"mismatch 叶子"(无
# 子行的拆分项目行), 取数/合计/筛选/成本汇总均按无子行叶子正确处理 → 无需破坏性迁移、无
# 数据丢失; 用户如想要嵌套形态可对该流程「返回初始」重拆。
# v12: 两层拆分模型——彻底去掉"拆分项目行(L2)", 拆分=流程行 + 平铺拆分科目行(L3叶子,
# 自带项目+识别)。auto_split/编辑/聚合全部扁平化。+1 触发现有库全量重拆为两层结构
# (安全阀保留用户行; 旧三层/扁平用户行作有效叶子兼容, 不做破坏性迁移)。
# v13(owner 2026-06-08): 拆分行项目名一律取自 sw_project_addr 干净 token(去后缀 "9 hrs"),
# project_name_from_detail 修正。**必须 +1** 否则旧库 hydrate 缓存仍是旧脏名/旧识别, 视图看不到修复。
# v15(owner 2026-06-10): 识别Cost Code 改用单元格内嵌描述做模糊匹配(流程原码格式如
# "006-1110" 与字典 "06-11-0010" 不一致, 但描述 "Framing Labor" 一致)。**必须 +1** 否则旧库
# hydrate 的旧识别结果仍是 unmatched, 流程视角看不到识别修复(owner 须重开 app 全量重拆)。
# v16(owner 2026-06-10): 修「导入预算后科目视角预算为空」根因——Cost Code 识别以科目释义字典
# 为输入并烘焙进 split_rows, 但拆分指纹原先不含字典状态: 字典在拆分之后才导入/变更时, 指纹不变
# →不重拆→识别恒为旧的 unmatched(实测真实库 278 个项目流程识别全为空)→预算按码挂不上→科目
# 视角预算列空。本版 +1 强制一次重拆, 并把字典指纹并入 compute_source_revision(见下), 之后字典
# 任何导入/增删改都会自动失效重拆。owner 须重开 app 全量重拆(~1-3min)。
# v17(owner 2026-06-10): 识别Cost Code 增加「释义兜底」第③步——前两步(码优先/短描述模糊)识别
# 不出时, 用科目释义中英文释义(scope_en/scope_zh)+短名的关键词/词组加权重叠保守补一个码(高精度,
# 宁缺毋滥)。**必须 +1** 否则旧库 hydrate 旧 unmatched, 看不到新增识别(owner 须重开 app 全量重拆)。
# v18(owner 2026-06-20 合同口径): 流程识别码「向合同对齐」(SplitEngine.set_contract_index + _align_to_
# contract): 流程在同二/一级有已签合同且识别收款单位匹配 → 调码到合同叶子(承诺口径取大不双计的前提)。
# 识别结果变化, **必须 +1** 强制全量重拆(否则旧库 hydrate 未对齐的旧码, 承诺口径会双计)。
# v19(owner 2026-06-21「显性所算」): 合同归属码不再按承包方式换码(recognize_contract_leaf_code 去掉
# 0010/0020/0030 换码)→ 合同对齐目标 = 登记码本身。受影响合同(段码登记被旧规则挪到 -0030 的)对齐
# 目标变化, **必须 +1** 强制全量重拆(否则旧库 hydrate 仍把流程对齐到旧的 -0030, 与新承诺码不同码→双计)。
_SPLIT_ALGORITHM_VERSION = "split-rules-v19"
SQLITE_FLOW_SOURCE = "SQLite:flow_transactions"

# 删除"自动行"时，跳过任何含用户行(is_user_modified=1)的记录。这些记录被用户
# 编辑/插入/删除过，应作为整体保留：否则重导/版本升级时会删掉它们的同级自动兄弟
# 行，而该记录因还剩用户行不算"missing"→不再重算→兄弟行永久丢失(拆分塌成只剩
# 编辑过的那一行)。无任何用户行时子查询为空，等价于原来的全删，行为不变。
_DELETE_AUTO_ROWS_SQL = (
    "DELETE FROM split_rows WHERE is_user_modified=0 "
    "AND record_id NOT IN (SELECT record_id FROM split_rows WHERE is_user_modified=1)"
)


def _revision_cache_for_db(db: Database) -> Dict[str, str]:
    cache = getattr(db, "_split_revision_cache", None)
    if cache is None:
        cache = {}
        setattr(db, "_split_revision_cache", cache)
    return cache


def is_sqlite_source(source_path: str) -> bool:
    return source_path == SQLITE_FLOW_SOURCE or str(source_path or "").startswith("SQLite:")


def compute_fingerprint(excel_path: str) -> str:
    """Cheap content fingerprint: mtime + size + sha1(first 1 MB).

    Returns ``""`` if the file can't be read (so callers treat the cache as
    stale and force a rebuild rather than crashing).
    """
    try:
        st = os.stat(excel_path)
    except OSError:
        return ""
    try:
        h = hashlib.sha1()
        with open(excel_path, "rb") as fh:
            h.update(fh.read(_FINGERPRINT_PREFIX_BYTES))
        return f"{_SPLIT_ALGORITHM_VERSION}|{int(st.st_mtime)}|{st.st_size}|{h.hexdigest()}"
    except OSError:
        return ""


def _table_exists(db: Database, table_name: str) -> bool:
    row = db.fetchone_ro(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
        (table_name,),
    )
    return row is not None


def _aggregate_fingerprint_hash(db: Database) -> str:
    if not _table_exists(db, "cloud_source_row_fingerprints"):
        return "0"
    row = db.fetchone_ro(
        """
        SELECT COUNT(*) AS n,
               COALESCE(MAX(row_hash), '') AS mx
        FROM cloud_source_row_fingerprints
        WHERE org_id='local' AND is_deleted=0
        """
    )
    if not row or int(row["n"] or 0) == 0:
        return "0"
    return f"{int(row['n'])}|{row['mx']}"


def _cost_code_dict_fingerprint(db: Database) -> str:
    """科目释义字典(cloud_cost_code_dict)的廉价指纹: count + max(updated_at)。

    Cost Code 识别以该字典为输入并烘焙进 split_rows; 字典导入/增删改后必须让流程识别失效重算,
    否则旧库 hydrate 的旧 unmatched 结果保留, 科目/费用类别视角看不到识别、预算按码挂不上
    (owner 报障: 导入预算后科目视角预算为空)。纳入拆分指纹即可在字典变更后下次开 app 自动重拆。"""
    if not _table_exists(db, "cloud_cost_code_dict"):
        return "0"
    row = db.fetchone_ro(
        "SELECT COUNT(*) AS n, COALESCE(MAX(updated_at), 0) AS mx "
        "FROM cloud_cost_code_dict WHERE COALESCE(is_deleted, 0) = 0"
    )
    if not row or int(row["n"] or 0) == 0:
        return "0"
    return f"{int(row['n'])}:{row['mx']}"


def _contract_ledger_fingerprint(db: Database) -> str:
    """合同台账(cloud_contract_ledger + _lines)的廉价指纹: count + max(updated_at)。

    合同口径(owner 2026-06-20): 流程识别码「向合同对齐」以台账(已签合同/识别叶子/识别收款单位)为输入,
    烘焙进 split_rows.recognized_cost_code。台账导入/增删改(改范围/承包方式/供应商/投标状态)后必须让
    流程对齐失效重拆, 否则旧库 hydrate 旧的未对齐码、承诺口径取大失准。纳入拆分指纹即可台账变更后下次
    开 app 自动重拆。"""
    parts = []
    for tbl in ("cloud_contract_ledger", "cloud_contract_ledger_lines"):
        if not _table_exists(db, tbl):
            parts.append("0")
            continue
        row = db.fetchone_ro(
            f"SELECT COUNT(*) AS n, COALESCE(MAX(updated_at), 0) AS mx "
            f"FROM {tbl} WHERE COALESCE(is_deleted, 0) = 0"
        )
        parts.append(f"{int(row['n'] or 0)}:{row['mx']}" if row else "0")
    return ",".join(parts)


def _master_data_fingerprint(db: Database) -> str:
    """项目/供应商主数据(+别名映射)的廉价指纹: 各表 count + max(updated_at)。

    审计 H5: 承诺索引(build_contract_index)的输出除台账/字典外, 还依赖 ProjectResolver/VendorResolver
    (归一项目名做去重、识别收款单位、流程向合同 align)。承诺缓存若只认台账/字典指纹, 改供应商别名/主数据
    或项目主数据后指纹不变 → 返回旧承诺/旧对齐口径, 直到台账或字典被碰或重开 app。纳入本指纹即让主数据
    变更也使承诺缓存失效。"""
    parts = []
    for tbl in (
        "cloud_project_master",
        "cloud_vendor_master",
        "cloud_project_mapping",
        "cloud_vendor_mapping",
    ):
        if not _table_exists(db, tbl):
            parts.append("0")
            continue
        row = db.fetchone_ro(
            f"SELECT COUNT(*) AS n, COALESCE(MAX(updated_at), 0) AS mx "
            f"FROM {tbl} WHERE COALESCE(is_deleted, 0) = 0"
        )
        parts.append(f"{int(row['n'] or 0)}:{row['mx']}" if row else "0")
    return ",".join(parts)


def clear_revision_cache(db: Database | None = None) -> None:
    """Drop cached source revisions (call after ingest or split invalidation)."""
    if db is None:
        return
    cache = getattr(db, "_split_revision_cache", None)
    if cache is not None:
        cache.clear()


def _flow_row_is_visible(request_no: object) -> bool:
    if request_no is None:
        return False
    text = str(request_no).strip().lower()
    if text in {"", "0", "0.0", "0.00", "nan", "none", "null", "n/a", "na"}:
        return False
    try:
        return float(text) != 0.0
    except ValueError:
        return bool(text)


def build_legacy_seq_to_source_row(db: Database) -> Dict[int, int]:
    """Map old 0-based load-order indices to ``source_row`` (matches loader.py)."""
    if not _table_exists(db, "flow_transactions"):
        return {}
    out: Dict[int, int] = {}
    seq = 0
    for row in db.fetchall_ro(
        """
        SELECT source_row, request_no FROM flow_transactions
        ORDER BY imported_at ASC, source_key ASC, source_row ASC, record_key ASC
        """
    ):
        if not _flow_row_is_visible(row["request_no"]):
            continue
        try:
            source_row = int(row["source_row"] or 0)
        except (TypeError, ValueError):
            continue
        if source_row > 0:
            out[seq] = source_row
            seq += 1
    return out


def flow_record_key_to_id(db: Database) -> Dict[str, int]:
    """Map business ``record_key`` → current ``record_id`` (hash of record_key)."""
    out: Dict[str, int] = {}
    if not _table_exists(db, "flow_transactions"):
        return out
    for row in db.fetchall_ro("SELECT record_key FROM flow_transactions"):
        rk = str(row["record_key"] or "").strip()
        if not rk:
            continue
        record_id = record_id_for_key(rk)
        if record_id > 0:
            out[rk] = record_id
    return out


def _master_data_revision(db: Database) -> str:
    parts: list[str] = []
    for table in ("cloud_project_master", "cloud_project_mapping"):
        if not _table_exists(db, table):
            parts.append("0")
            continue
        row = db.fetchone_ro(
            f"SELECT COALESCE(MAX(updated_at), 0) AS mx FROM {table} WHERE org_id='local'"
        )
        parts.append(str(row["mx"] if row else 0))
    return "|".join(parts)


def compute_source_revision(db: Database, source_path: str) -> str:
    """Content revision for virtual SQLite sources (not file-backed).

    NOTE (item 1C-2, owner 稳定性原则): the master-data revision is intentionally
    NOT part of the key. Editing the standard Project/Vendor tables must NOT
    trigger a full re-split — already-split rows stay frozen and only change on
    explicit user edits. (Per-row recognition is likewise frozen; the displayed
    识别项目名称 follows a master rename live in the presenter, no re-split needed.)
    ``_master_data_revision`` is kept for reference but no longer feeds the key.
    """
    if not is_sqlite_source(source_path):
        return ""
    if not _table_exists(db, "flow_transactions"):
        return ""
    row = db.fetchone_ro(
        "SELECT COUNT(*) AS n, COALESCE(MAX(imported_at), 0) AS imported_mx FROM flow_transactions"
    )
    flow_count = int(row["n"] or 0) if row else 0
    imported_mx = row["imported_mx"] if row else 0
    fp_hash = _aggregate_fingerprint_hash(db)
    # 科目释义字典是 Cost Code 识别的输入 → 并入指纹, 字典变更后自动失效重拆(v16 根因修复)。
    dict_fp = _cost_code_dict_fingerprint(db)
    # 合同台账是「流程向合同对齐」的输入(v18 合同口径) → 并入指纹, 台账变更后自动失效重拆。
    ledger_fp = _contract_ledger_fingerprint(db)
    return f"{_SPLIT_ALGORITHM_VERSION}|sqlite|{flow_count}|{imported_mx}|{fp_hash}|{dict_fp}|{ledger_fp}"


def compute_cache_fingerprint(db: Database, source_path: str) -> str:
    """Unified fingerprint for Excel files or SQLite flow_transactions."""
    if is_sqlite_source(source_path):
        cache = _revision_cache_for_db(db)
        cached = cache.get(source_path)
        if cached is not None:
            return cached
        fp = compute_source_revision(db, source_path)
        if fp:
            cache[source_path] = fp
        return fp
    return compute_fingerprint(source_path)


def flow_record_key_map(db: Database) -> Dict[int, str]:
    """Map stable ``record_id`` (hash of record_key) → business ``record_key``.

    卡顿根治: 此前每次编辑(金额/项目/科目)经 update_for_records 都全表扫 flow_transactions(3万行)
    + 逐行哈希 ≈ 90ms 压在界面线程。该映射只依赖 flow_transactions 的 record_key(导入/同步才变,
    编辑拆分行/单元格**不动** flow_transactions)。按廉价指纹(行数+max(updated_at))缓存在 db 上:
    指纹不变直接复用, 省掉全表扫; flow_transactions 任何增删改(updated_at/行数变)→ 指纹变 → 重算,
    绝不返回陈旧映射(record_key 错位会污染同步/孤儿清理, 故宁可指纹过度敏感: 改一条流程也重算一次)。"""
    if not _table_exists(db, "flow_transactions"):
        return {}
    fp_row = db.fetchone_ro(
        "SELECT COUNT(*) AS n, COALESCE(MAX(updated_at), 0) AS mx FROM flow_transactions"
    )
    fp = (int(fp_row["n"] or 0), fp_row["mx"]) if fp_row else (0, 0)
    cached = getattr(db, "_flow_record_key_map_cache", None)
    if cached is not None and cached[0] == fp:
        return cached[1]
    out: Dict[int, str] = {}
    for row in db.fetchall_ro("SELECT record_key FROM flow_transactions"):
        rk = str(row["record_key"] or "").strip()
        if not rk:
            continue
        record_id = record_id_for_key(rk)
        if record_id > 0:
            out[record_id] = rk
    setattr(db, "_flow_record_key_map_cache", (fp, out))
    return out


def invalidate_source_split_cache(db: Database, source_path: str = SQLITE_FLOW_SOURCE) -> None:
    """Drop split cache meta so revision is recomputed; keeps rows for SWR hydrate."""
    clear_revision_cache(db)
    SplitCacheMetaDAO(db).clear(source_path)


def invalidate_split_rows_for_record_keys(db: Database, record_keys: Iterable[str]) -> int:
    """Remove auto-generated split rows for changed source keys."""
    keys = [str(k).strip() for k in record_keys if str(k).strip()]
    if not keys or not _table_exists(db, "split_rows"):
        return 0
    cols = {row["name"] for row in db.fetchall_ro("PRAGMA table_info(split_rows)")}
    if "record_key" not in cols:
        return 0
    placeholders = ",".join("?" for _ in keys)
    with db.transaction() as conn:
        cur = conn.execute(
            f"""
            DELETE FROM split_rows
            WHERE is_user_modified=0 AND record_key IN ({placeholders})
            """,
            keys,
        )
        return int(cur.rowcount or 0)


def record_ids_for_sources(db: Database, source_keys: Iterable[str]) -> set[int]:
    """C3+ Stage B(信息数据网络): 给定变化的来源(source_key), 返回这些来源现有流程行的 ``record_id`` 集。

    源流程数据同步下来时 ``source_applied`` 精确告诉我们「变了哪几个源」。只有这些源的记录的拆分
    可能变化——其余源的流程内容逐字节未变, 拆分(及烘焙其中的识别)与全量重拆完全相同, 故无需重拆。
    据此把后台重拆的 ``missing`` 集从「全部非冻结记录」窄化到「变化来源的记录」(含新增行)。
    """
    keys = [str(k).strip() for k in source_keys if str(k).strip()]
    if not keys or not _table_exists(db, "flow_transactions"):
        return set()
    placeholders = ",".join("?" for _ in keys)
    out: set[int] = set()
    for row in db.fetchall_ro(
        f"SELECT record_key FROM flow_transactions WHERE source_key IN ({placeholders})",
        keys,
    ):
        rk = str(row["record_key"] or "").strip()
        if not rk:
            continue
        rid = record_id_for_key(rk)
        if rid > 0:
            out.add(rid)
    return out


def staleness_is_source_content_only(cached_fp: str, current_fp: str) -> bool:
    """C3+ Stage B 安全闸: 判定拆分缓存「过期」是否**仅由源流程内容变化**引起(而非算法升级/字典变更)。

    SQLite 拆分指纹 = ``version|sqlite|flow_count|imported_mx|fp_hash|dict_fp|ledger_fp``。只有当新旧指纹的
    **算法版本(version)、科目字典(dict_fp)、合同台账(ledger_fp)都相同**, 过期才纯粹来自源行的增删改——此时
    未变来源的拆分与全量重拆逐字节相同, 窄化重拆安全。版本一变(app 升级换了拆分规则)/字典一变(Cost Code
    识别输入变了)/台账一变(向合同对齐目标变了)→ 必须全量重拆, 返回 False(退回原行为, 绝不漏算/滞后, owner #3)。
    """
    cached = str(cached_fp or "").split("|")
    current = str(current_fp or "").split("|")
    # 两者都须是 sqlite 形态且字段齐全(7 段: ...|dict_fp|ledger_fp); 任一不是 → 不能证明安全 → False。
    if len(cached) < 7 or len(current) < 7:
        return False
    if cached[1] != "sqlite" or current[1] != "sqlite":
        return False
    # ★审计 A2(2026-06-21): 必须也比 idx6 ledger_fp。漏比它 → 合同台账变(别机同步/本地改)时仍判「仅源
    # 内容变」→ 只重拆变化来源的记录, 跳过其余受新合同影响的流程行的「向合同对齐」→ 承诺与实付落两兄弟码
    # 被 max 各算一次 = 已发生双计。
    return cached[0] == current[0] and cached[5] == current[5] and cached[6] == current[6]


def staleness_is_recognition_only(cached_fp: str, current_fp: str) -> bool:
    """P3 增量重识别安全闸(增补15): 判定拆分缓存「过期」是否**仅由识别输入(科目字典/合同台账)变化**
    引起, 而源流程内容与算法版本都没变。

    SQLite 拆分指纹 = ``version|sqlite|flow_count|imported_mx|fp_hash|dict_fp|ledger_fp``(7 段)。返回 True
    当且仅当: **算法版本(idx0) 与 源内容三段(flow_count idx2 / imported_mx idx3 / fp_hash idx4) 全相同**,
    且 dict_fp(idx5) 或 ledger_fp(idx6) **至少一个不同**。

    ★关键不变量(已码证): split_rows 的**结构字段**(level/parent/project_name/cost_code/split_amount/
    basis/flags)只由流程记录内容经 ``auto_split`` 派生, **不依赖字典/合同台账**; 后两者**只**影响识别字段
    (recognized_cost_code/_state/_desc)。故此种过期下「对全部非冻结 record 就地重识别(``re_recognize_flows``)」
    与「全量 ``store_all`` 重拆」产出 split_rows **逐字节相同**(结构不变只识别变、split_amount 守恒)→ 可用
    秒级增量重识别替代 1-3min 全量重拆(owner 报的「导入完成风暴」)。

    安全方向(铁律「不漏算/不旧数据」): 算法版本一变(app 升级换拆分规则)或源内容任一段变 → 结构可能变 →
    返回 False(退回原全量/Stage-B 路径)。非 sqlite / 段数<7 → False。两指纹完全相同(没过期)→ False(无需
    动作, 由 status.fresh 处理)。**调用方铁律**: 据此走增量后, 推进指纹**当且仅当**已对全部非冻结 record
    重识别并落库(见增补15 护栏); 部分覆盖路径禁止推进。
    """
    cached = str(cached_fp or "").split("|")
    current = str(current_fp or "").split("|")
    # 两者都须是 sqlite 形态且字段齐全(7 段); 任一不是 → 不能证明结构等价 → False。
    if len(cached) < 7 or len(current) < 7:
        return False
    if cached[1] != "sqlite" or current[1] != "sqlite":
        return False
    # 算法版本(idx0) + 源内容三段(idx2/3/4)必须全同 —— 这是「结构不变」的前提。
    if cached[0] != current[0]:
        return False
    if cached[2] != current[2] or cached[3] != current[3] or cached[4] != current[4]:
        return False
    # 且 dict_fp(idx5) 或 ledger_fp(idx6) 至少一个不同(确有识别输入变化, 才需重识别)。
    return cached[5] != current[5] or cached[6] != current[6]


# ---------------------------------------------------------------------------
# Service
# ---------------------------------------------------------------------------


@dataclass
class CacheStatus:
    fresh: bool
    fingerprint: str
    row_count: int = 0
    record_count: int = 0


class SplitCacheService:
    """Read/write the persistent split-row cache."""

    # 卡顿根治 P2: 批量写库的分批参数——每批记录数 + 批间让锁时长。
    _WRITE_BATCH_RECORDS = 500
    _WRITE_BATCH_SLEEP_S = 0.005

    def __init__(self, db: Database):
        self.db = db
        self._meta = SplitCacheMetaDAO(db)
        self._rows = SplitRowDAO(db)

    # ---- staleness check --------------------------------------------------
    def status(self, excel_path: str) -> CacheStatus:
        fp = compute_cache_fingerprint(self.db, excel_path)
        if not fp:
            return CacheStatus(fresh=False, fingerprint="")
        entry = self._meta.get(excel_path)
        persisted = self.persisted_row_count()
        if not entry:
            return CacheStatus(fresh=False, fingerprint=fp, row_count=persisted)
        fresh = entry["fingerprint"] == fp
        row_count = max(int(entry["row_count"]), persisted)
        return CacheStatus(
            fresh=fresh,
            fingerprint=fp,
            row_count=row_count,
            record_count=int(entry["record_count"]),
        )

    def is_fresh(self, excel_path: str) -> bool:
        return self.status(excel_path).fresh

    def cached_fingerprint(self, excel_path: str) -> str:
        """已落盘的拆分缓存指纹(meta 里存的那个); 无缓存条目返回 ""。供 Stage B 判定过期原因。"""
        entry = self._meta.get(excel_path)
        return str(entry["fingerprint"]) if entry else ""

    def persisted_row_count(self) -> int:
        row = self.db.fetchone_ro("SELECT COUNT(*) AS n FROM split_rows")
        return int(row["n"] or 0) if row else 0

    def try_hydrate(self, engine: SplitEngine, records: Sequence | None = None) -> int:
        """Load persisted rows into ``engine``; returns row count hydrated."""
        rows = self.load_all()
        if not rows:
            return 0
        remapped = self._remap_hydrate_rows(rows, records)
        engine.hydrate_from_db_rows(remapped)
        return len(remapped)

    def _remap_hydrate_rows(
        self,
        rows: List[Dict],
        records: Sequence | None,
    ) -> List[Dict]:
        """Align persisted ``record_id`` values with current in-memory ids."""
        valid_ids: set[int] = set()
        key_to_id: Dict[str, int] = {}
        if records:
            for rec in records:
                try:
                    rid = int(getattr(rec, "record_id", 0) or 0)
                except (TypeError, ValueError):
                    continue
                if rid <= 0:
                    continue
                valid_ids.add(rid)
                rk = str(getattr(rec, "record_key", "") or "").strip()
                if rk:
                    key_to_id[rk] = rid
        id_to_key = flow_record_key_map(self.db)
        key_to_id.update(flow_record_key_to_id(self.db))
        seq_map = build_legacy_seq_to_source_row(self.db)

        out: List[Dict] = []
        for row in rows:
            item = dict(row)
            try:
                old_rid = int(item.get("record_id") or 0)
            except (TypeError, ValueError):
                old_rid = 0
            new_rid = old_rid
            if old_rid not in valid_ids:
                rk = str(item.get("record_key") or "").strip() or id_to_key.get(old_rid, "")
                if rk and rk in key_to_id:
                    new_rid = key_to_id[rk]
                elif old_rid in seq_map:
                    new_rid = seq_map[old_rid]
            if new_rid > 0:
                item["record_id"] = new_rid
            out.append(item)
        return out

    # ---- whole-table load -------------------------------------------------
    def load_all(self) -> List[Dict]:
        """Return the persisted split-row rows ready for ``SplitEngine.hydrate_from_db_rows``."""
        return [dict(r) for r in self._rows.all_rows()]

    # ---- bulk write -------------------------------------------------------
    def store_all(
        self,
        excel_path: str,
        fingerprint: str,
        engine: SplitEngine,
        *,
        clear_first: bool = True,
    ) -> int:
        """Persist every SplitRow currently held by ``engine``.

        Returns the number of rows persisted. We DELETE non-user-modified rows
        first so a refresh that yields fewer rows for a record doesn't leave
        stragglers behind, then INSERT OR REPLACE the engine state.

        卡顿根治 P2: 写库**分批事务**(每批 ``_WRITE_BATCH_RECORDS`` 条记录) + 批间 sleep 让锁。
        原先 ~35k 行在一个事务里写, 持全库锁 10-60 秒, 主线程(UI)一切查库排队卡死。分批后单次
        持锁 < ~1 秒。meta 指纹仍在**全部写完后**才落(中途崩溃=stale=下次重拆, 无半成品风险)。
        """
        rows_written = 0
        record_count = 0
        key_map = flow_record_key_map(self.db)
        items = list(engine.rows_by_record.items())
        batch = self._WRITE_BATCH_RECORDS
        for start in range(0, max(len(items), 1), batch):
            chunk = items[start : start + batch]
            with self.db.transaction() as conn:
                if clear_first and start == 0:
                    conn.execute(_DELETE_AUTO_ROWS_SQL)
                for record_id, rows in chunk:
                    record_count += 1
                    record_key = key_map.get(int(record_id), "")
                    for r in rows:
                        self._insert_split_row(conn, r, record_key)
                        rows_written += 1
            if start + batch < len(items):
                time.sleep(self._WRITE_BATCH_SLEEP_S)  # 让主线程拿锁
        self._meta.set(excel_path, fingerprint, rows_written, record_count)
        clear_revision_cache(self.db)
        return rows_written

    def user_modified_record_ids(self) -> set:
        """含用户手改行(is_user_modified=1)的 record_id 集——这些记录整体冻结, 不参与自动重拆
        (与 ``_DELETE_AUTO_ROWS_SQL``/``clear_auto_rows`` 同一安全阀规则)。"""
        if not _table_exists(self.db, "split_rows"):
            return set()
        out = set()
        for r in self.db.fetchall_ro(
            "SELECT DISTINCT record_id FROM split_rows WHERE is_user_modified=1"
        ):
            try:
                out.add(int(r["record_id"]))
            except (TypeError, ValueError):
                continue
        return out

    def finalize_incremental(
        self,
        excel_path: str,
        fingerprint: str,
        engine: SplitEngine,
    ) -> None:
        """Refresh meta after incremental precompute without wiping existing rows."""
        # P1(SWR 收尾): stale 启动不再预清空旧行(先显示), 改在重拆完成时收口——清掉「源头
        # flow_transactions 已不存在」的孤儿自动行(按非空 record_key 对照, 单条 SQL;
        # 不动用户手改行; 留空 record_key 的远古行交全量 store_all 清理)。
        try:
            if _table_exists(self.db, "flow_transactions"):
                self.db.execute(
                    "DELETE FROM split_rows WHERE is_user_modified=0 AND record_key != '' "
                    "AND record_key NOT IN (SELECT record_key FROM flow_transactions)"
                )
        except Exception as e:  # noqa: BLE001 — 收尾清理失败不应中断指纹落盘
            print(f"finalize orphan prune warning: {e}")
        row_count = self.persisted_row_count()
        record_count = len(getattr(engine, "rows_by_record", {}) or {})
        self._meta.set(excel_path, fingerprint, row_count, record_count)
        clear_revision_cache(self.db)

    def finalize_recognition_realign(
        self,
        excel_path: str,
        fingerprint: str,
        engine: SplitEngine,
    ) -> None:
        """P3(增补16): 增量重识别(``re_recognize_flows`` 对**全部非冻结 record** 重识别并落库)后,
        把缓存指纹推进到**当前**值, 使下次启动 ``status.fresh=True`` 不再全量重拆(治"导入完成"风暴)。

        ★调用契约(铁律·漏拆=旧数据, 绝不可破): **仅**在『已对全部非冻结 record 调过
        ``re_recognize_flows`` 且把改了码的 record 落库』之后调用。任何只覆盖部分 record 的路径
        (单格编辑、部分 hydrate、只换 index 未重识别)**禁止**调用——否则指纹被谎报成新值, 未重识别的
        record 在 DB 里留旧码 → 下次启动判 fresh 跳过重拆 → 永久旧数据(踩红线)。``fingerprint`` 必须是
        ``compute_cache_fingerprint(db, source)`` 的最新值(已含新 dict_fp/ledger_fp)。

        与 ``finalize_incremental`` 的区别: 重识别**不改结构**(不增删 record/不动 split_amount), 故
        **不做孤儿清理**(那是源行删除场景, 此处无源行变化, 跳过更安全=绝不删任何 split_rows); 只刷
        meta 指纹 + 清进程内指纹缓存。本方法**不写/不删任何 split_rows**。
        """
        row_count = self.persisted_row_count()
        record_count = len(getattr(engine, "rows_by_record", {}) or {})
        self._meta.set(excel_path, fingerprint, row_count, record_count)
        clear_revision_cache(self.db)

    # ---- incremental update ----------------------------------------------
    def update_for_records(
        self,
        excel_path: str,
        engine: SplitEngine,
        changed_record_ids: Iterable[int],
    ) -> int:
        """Re-persist only the supplied records (used after edits / refresh).

        Does NOT update the fingerprint; the caller decides whether the cache
        as a whole remains fresh.

        P2: 同 ``store_all``——分批事务 + 批间让锁(增量全量重拆 24k 记录也走本方法, 原先一个
        事务持锁数十秒锁死 UI)。
        """
        rows_written = 0
        key_map = flow_record_key_map(self.db)
        ids = list(changed_record_ids)
        batch = self._WRITE_BATCH_RECORDS
        for start in range(0, len(ids), batch):
            chunk = ids[start : start + batch]
            with self.db.transaction() as conn:
                for rid in chunk:
                    conn.execute(
                        "DELETE FROM split_rows WHERE record_id=? AND is_user_modified=0",
                        (rid,),
                    )
                    record_key = key_map.get(int(rid), "")
                    for r in engine.rows_by_record.get(rid, []):
                        self._insert_split_row(conn, r, record_key)
                        rows_written += 1
            if start + batch < len(ids):
                time.sleep(self._WRITE_BATCH_SLEEP_S)  # 让主线程拿锁
        return rows_written

    def replace_record_rows(self, engine: SplitEngine, changed_record_ids: Iterable[int]) -> int:
        """全量替换若干 record 的所有 split_rows(删该 record 全部行再插当前引擎行)。

        与 ``update_for_records`` 的区别：后者只删 ``is_user_modified=0`` 的自动行(安全阀)，
        因此识别重构/撤销/返回初始 中**被移除的旧用户行**删不掉、会在库里残留。本方法删全部，
        用于这些"必须以引擎当前状态为准"的写回。
        """
        rows_written = 0
        key_map = flow_record_key_map(self.db)
        with self.db.transaction() as conn:
            for rid in changed_record_ids:
                conn.execute("DELETE FROM split_rows WHERE record_id=?", (int(rid),))
                record_key = key_map.get(int(rid), "")
                for r in engine.rows_by_record.get(int(rid), []):
                    self._insert_split_row(conn, r, record_key)
                    rows_written += 1
        return rows_written

    def invalidate(self, excel_path: str) -> None:
        """Force the next start to recompute splits (e.g. after a 自动更新)."""
        clear_revision_cache(self.db)
        self._meta.clear(excel_path)

    def clear_auto_rows(self) -> int:
        """Delete every non-user-modified split row.

        Used when the cache is stale: legacy persisted rows can carry
        ``record_id`` values from an older import's row numbering (with empty
        ``record_key``) that collide with current ids and mis-attach splits to
        the wrong flow rows. Dropping them lets the precompute rebuild a clean,
        correctly-aligned, ``record_key``-stamped tree. User edits are kept.
        """
        if not _table_exists(self.db, "split_rows"):
            return 0
        with self.db.transaction() as conn:
            cur = conn.execute(_DELETE_AUTO_ROWS_SQL)
            return cur.rowcount or 0

    def _insert_split_row(self, conn, r: SplitRow, record_key: str = "") -> None:
        # 无流程成本合成行绝不持久化到 split_rows: 它每次刷新从 OffProcessCostDAO 重建(删除即消失),
        # 写进缓存表会变成“假流程拆分”被当真实数据 hydrate、还会随 split 缓存版本 bump 漏删。
        if getattr(r, "is_off_process", False):
            return
        # v28 手动行同步: 持久化总带 org_id='local' + is_deleted=0(写回引擎当前行=未删态)。
        # 软删 tombstone(is_deleted=1)只由删除流程的独立 UPDATE 打、且不在引擎里, 故永不经此路径被重置;
        # 恢复时该行重回引擎→经此写回 is_deleted=0(=取消 tombstone), 正合期望。同步键=row_id(新增行 uuid
        # 后缀全局唯一, 编辑的自动行 row_id 各机一致), 无需 sync_uid。
        conn.execute(
            """
            INSERT OR REPLACE INTO split_rows(
                row_id, record_id, record_key, parent_row_id, level, sort_order,
                project_name, cost_code, split_amount, split_basis,
                warning_flags, is_user_modified, updated_at,
                recognized_project_id, recognized_project_state, recognized_project_name,
                recognized_cost_code, recognized_cost_code_state, recognized_cost_code_desc,
                org_id, is_deleted
            ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                r.row_id,
                r.record_id,
                record_key or None,
                r.parent_row_id,
                r.level,
                r.sort_order,
                r.project_name,
                r.cost_code,
                float(r.split_amount or 0.0),
                r.split_basis or "",
                self._json_flags(r.warning_flags),
                1 if r.is_user_modified else 0,
                time.time(),
                r.recognized_project_id or "",
                r.recognized_project_state or "",
                r.recognized_project_name or "",
                r.recognized_cost_code or "",
                r.recognized_cost_code_state or "",
                r.recognized_cost_code_desc or "",
                "local",
                0,
            ),
        )

    # ---- internal --------------------------------------------------------
    @staticmethod
    def _json_flags(flags: Sequence[str]) -> str:
        import json

        return json.dumps(list(flags or []))


def split_row_to_persist_dict(row: SplitRow) -> dict:
    return {
        "row_id": row.row_id,
        "parent_row_id": row.parent_row_id,
        "level": row.level,
        "sort_order": row.sort_order,
        "project_name": row.project_name,
        "cost_code": row.cost_code,
        "split_amount": float(row.split_amount or 0.0),
        "split_basis": row.split_basis or "",
        "warning_flags": list(row.warning_flags or []),
        "is_user_modified": row.is_user_modified,
        "recognized_project_id": row.recognized_project_id or "",
        "recognized_project_state": row.recognized_project_state or "",
        "recognized_project_name": row.recognized_project_name or "",
        "recognized_cost_code": row.recognized_cost_code or "",
        "recognized_cost_code_state": row.recognized_cost_code_state or "",
        "recognized_cost_code_desc": row.recognized_cost_code_desc or "",
    }


def persist_engine_splits(
    db: Database,
    engine: SplitEngine,
    record_ids: Iterable[int] | None = None,
) -> int:
    """Write in-memory split rows to SQLite for scoped presenters and cost summary."""
    ids = list(dict.fromkeys(int(rid) for rid in (record_ids or engine.rows_by_record.keys())))
    dao = SplitRowDAO(db)
    rows_written = 0
    for record_id in ids:
        split_rows = engine.rows_by_record.get(record_id, [])
        if not split_rows:
            continue
        dao.replace_for_record(
            record_id,
            [split_row_to_persist_dict(row) for row in split_rows],
        )
        rows_written += len(split_rows)
    return rows_written

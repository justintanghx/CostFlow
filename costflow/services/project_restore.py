"""按项目数据恢复(救命功能·owner 第1问·计划 §5/§5.5)—— **只读预览**引擎。

# 大白话
"把某个项目的数据,恢复到某个历史时间点的样子"。来源 = 本地 ``auto_cache`` 整库快照
(``state/auto_cache/cache_YYYYMMDD_HHMMSS.zip`` 里的 ``costflow.db``)。本模块只**预览**:把快照里
**该项目**的行,与当前库逐行比,分成三类——**将改**(内容不同)、**将复活**(快照有效、当前缺/软删)、
**将软删**(当前有效、快照里没有=快照后新增的)——并标出"**快照后被别人改过**"的行(默认不勾,防把别人的新
改动覆盖掉)。**绝不写库**。

# 为什么先只做"只读预览"
末步"前向写"(经 ``mirror_write.gated_upsert`` 集中闸 + 入队 LWW 传播)是真正动数据的一步,牵涉 owner
**5 项决策**(陈旧覆盖默认 / 回溯深度 / 谁能恢复 / 是否上服务器 PITR / 是否二次审批),须 owner 拍板后另做。
只读预览**决策无关、零风险**,可先建好让 owner 真机看效果。

# ★PITR=off(2026-06-26 owner 真机实测 ``archive_mode=off``)
自建 Supabase **无服务器 PITR/时光机**。故恢复地基 = **本地快照**(且本地快照无异地副本,见 §4 缺口③)。
"陈旧覆盖到云后旧值不可逆"(§4 缺口②)成立 → 预览里"快照后被别人改过"默认不勾就是这个的正解。

# 口径复用
"两行业务内容是否相同" 复用 ``mirror_write`` 的**业务列定义** + ``_val_eq``(与同步/写入闸同一口径,跨表统一)。
快照库用**只读 raw sqlite** 打开(绝不经会跑迁移的 Database 包装 → 不动历史快照一个字节)。flag
``COSTFLOW_PROJECT_RESTORE``(默认关;只读预览本身无害,gating 留给将来接 UI/写回)。
"""

from __future__ import annotations

import os
import re
import sqlite3
import tempfile
import zipfile
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Sequence, Tuple
from urllib.parse import quote

from .mirror_write import (
    _NON_BUSINESS_COMMON,
    _NON_BUSINESS_PER_TABLE,
    _val_eq,
)

#: 按项目恢复总开关(默认关)。只读预览无害; gating 主要留给将来 UI 入口/写回。
PROJECT_RESTORE = os.environ.get("COSTFLOW_PROJECT_RESTORE", "0") == "1"

#: 快照文件名: cache_YYYYMMDD_HHMMSS.zip。
_SNAP_RE = re.compile(r"cache_(\d{8})_(\d{6})\.zip$")
#: 快照 zip 里的整库文件名(见 cache.py snapshot(): arcname='costflow.db')。
_SNAP_DB_ARCNAME = "costflow.db"

#: 非 MIRROR_ENTITIES 但需纳入按项目恢复的表(主键)。``cell_state``(Lane A 单元格覆盖, 无项目列 → 经
#: split_rows 反查) —— split_rows 本身已在 MIRROR_ENTITIES。
_EXTRA_TABLES: List[Tuple[str, Tuple[str, ...]]] = [("cell_state", ("record_id", "column"))]


@dataclass(frozen=True)
class RestoreSnapshot:
    """一个可恢复时间点(本地快照)。"""

    path: str
    timestamp: float  # epoch 秒(由文件名解析)
    label: str  # 给人看的 "YYYY-MM-DD HH:MM:SS"


@dataclass(frozen=True)
class RestoreChange:
    """预览里的一条"将发生的改动"。``kind`` ∈ {change, revive, soft_delete}。"""

    table: str
    key: Tuple  # 主键值(不含 org)
    kind: str
    contested: bool  # 快照后被别人改过(默认不勾,防覆盖他人新改动)


def list_snapshots(cache_dir: str) -> List[RestoreSnapshot]:
    """枚举 ``cache_dir`` 下的快照, 按时间**从新到旧**排序(供"选时间点")。目录不存在 → 空。"""
    import time as _time

    out: List[RestoreSnapshot] = []
    try:
        names = os.listdir(cache_dir)
    except OSError:
        return out
    for name in names:
        m = _SNAP_RE.search(name)
        if not m:
            continue
        ymd, hms = m.group(1), m.group(2)
        try:
            tm = _time.strptime(ymd + hms, "%Y%m%d%H%M%S")
            ts = _time.mktime(tm)
        except (ValueError, OverflowError):
            continue
        label = f"{ymd[0:4]}-{ymd[4:6]}-{ymd[6:8]} {hms[0:2]}:{hms[2:4]}:{hms[4:6]}"
        out.append(RestoreSnapshot(os.path.join(cache_dir, name), ts, label))
    out.sort(key=lambda s: s.timestamp, reverse=True)
    return out


def open_snapshot_db(zip_path: str) -> Tuple[sqlite3.Connection, str]:
    """从快照 zip 解出 ``costflow.db`` 到临时文件, **只读**打开(不经迁移, 不动快照)。

    返回 ``(conn, tmp_path)``; 调用方用完须 ``conn.close()`` 并删 ``tmp_path``(见 :func:`close_snapshot_db`)。"""
    tmpdir = tempfile.mkdtemp(prefix="cf_restore_")
    with zipfile.ZipFile(zip_path) as zf:
        zf.extract(_SNAP_DB_ARCNAME, tmpdir)
    db_path = os.path.join(tmpdir, _SNAP_DB_ARCNAME)
    uri_path = quote(db_path, safe=":/\\")
    conn = sqlite3.connect(f"file:{uri_path}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn, db_path


def close_snapshot_db(conn: sqlite3.Connection, tmp_path: str) -> None:
    """关连接 + 清临时文件(尽力, 不抛)。"""
    try:
        conn.close()
    except Exception:  # noqa: BLE001
        pass
    try:
        os.remove(tmp_path)
        os.rmdir(os.path.dirname(tmp_path))
    except OSError:
        pass


def _columns(conn: sqlite3.Connection, table: str) -> List[str]:
    try:
        return [str(r[1]) for r in conn.execute(f"PRAGMA table_info({table})")]  # r[1]=name
    except sqlite3.Error:
        return []


def _business_cols(conn: sqlite3.Connection, table: str, key_cols: Sequence[str]) -> List[str]:
    """该表业务列(同 mirror_write.business_cols 口径: 全列 − 主键 − 非业务列)—— 用 raw sqlite 算, 免迁移包装。"""
    exclude = set(key_cols) | _NON_BUSINESS_COMMON | _NON_BUSINESS_PER_TABLE.get(table, frozenset())
    return sorted(c for c in _columns(conn, table) if c not in exclude)


def _row_key(row: Any, key_cols: Sequence[str]) -> Tuple:
    return tuple(row[c] if c in row.keys() else None for c in key_cols)


def _scoped_rows(
    conn: sqlite3.Connection, table: str, key_cols: Sequence[str], project_id: str
) -> Dict[Tuple, sqlite3.Row]:
    """某表里**属于该项目**的行(键 → 行)。三种归属判定(实测 schema 2026-06-26):
    ①带 ``project_id`` 列(多数 cloud_* 表)→ 直接过滤; ②``split_rows`` 自带 ``recognized_project_id`` → 直接过滤;
    ③``cell_state`` 只有 ``record_id``(无项目列)→ 经 ``split_rows.recognized_project_id`` 反查该项目的 record_id
    (``flow_transactions`` 无 record_id 列, 故 JOIN 走 split_rows)。判不定归属 → 不纳入(归属未定默认不恢复)。"""
    cols = set(_columns(conn, table))
    if not cols:
        return {}
    if "project_id" in cols:
        sql = f"SELECT * FROM {table} WHERE project_id=?"  # noqa: S608 — table 来自固定注册表
    elif "recognized_project_id" in cols:  # split_rows: 自带识别项目
        # 只取**手改** split 行(is_user_modified=1): 自动派生行各机由同源重算、不该被恢复触碰(恢复它们
        # 既不入队传播[触发器只对手改行开火]又会被下次重拆 DELETE WHERE is_user_modified=0 抹掉)。与
        # split_row 同步铁律"只推手改行"一致。
        extra = " AND COALESCE(is_user_modified,0)=1" if "is_user_modified" in cols else ""
        sql = f"SELECT * FROM {table} WHERE recognized_project_id=?{extra}"  # noqa: S608
    elif "record_id" in cols:  # cell_state: 经 split_rows 反查该项目的 record_id
        sql = (
            f"SELECT * FROM {table} WHERE record_id IN "  # noqa: S608
            "(SELECT record_id FROM split_rows WHERE recognized_project_id=?)"
        )
    else:
        return {}  # 无项目归属列 → 不纳入(归属未定默认不恢复)
    try:
        rows = conn.execute(sql, (project_id,)).fetchall()
    except sqlite3.Error:
        return {}
    return {_row_key(r, key_cols): r for r in rows}


def _is_active(row: Any) -> bool:
    keys = row.keys()
    if "is_deleted" not in keys:
        return True
    return int((row["is_deleted"] or 0)) == 0


def _updated_at(row: Any) -> float:
    try:
        return float(row["updated_at"]) if "updated_at" in row.keys() else 0.0
    except (TypeError, ValueError):
        return 0.0


def key_cols_for(table: str) -> Tuple[str, ...]:
    """该表主键列(恢复写回定位行用)。``cell_state`` 等非 MIRROR_ENTITIES 表查 ``_EXTRA_TABLES``; 余查注册表。"""
    for t, kc in _EXTRA_TABLES:
        if t == table:
            return kc
    from .mirror_write import _key_cols_for

    return _key_cols_for(table)


def _mirror_tables() -> List[Tuple[str, Tuple[str, ...]]]:
    """(表名, 主键列) 列表 —— 取自 sync_engine.MIRROR_ENTITIES。取不到 → 空。"""
    try:
        from .sync_engine import MIRROR_ENTITIES

        return [(m.table, tuple(m.key_cols)) for m in MIRROR_ENTITIES.values()]
    except Exception:  # noqa: BLE001
        return []


def preview_project_restore(
    live_conn: sqlite3.Connection,
    snap_conn: sqlite3.Connection,
    project_id: str,
    snapshot_ts: float,
    tables: Optional[Sequence[Tuple[str, Tuple[str, ...]]]] = None,
) -> List[RestoreChange]:
    """**只读**预览: 把该项目从当前库恢复到快照时间点, 会发生哪些改动。

    逐(带 project_id 的)镜像表, 把快照-该项目-行 与 当前-该项目-行 比:
    - 快照有效 & 当前有效 & 业务列不同 → ``change``(``contested`` = 当前 updated_at > 快照时间, 即快照后被改过)。
    - 快照有效 & 当前缺/软删 → ``revive``。
    - 当前有效 & 快照里没有(=快照后新增) → ``soft_delete``(``contested`` = 当前 updated_at > 快照时间)。
    业务内容相同 → 不列(无改动)。**绝不写库**。"""
    table_list = list(tables) if tables is not None else (_mirror_tables() + _EXTRA_TABLES)
    out: List[RestoreChange] = []
    for table, key_cols in table_list:
        snap = _scoped_rows(snap_conn, table, key_cols, project_id)
        live = _scoped_rows(live_conn, table, key_cols, project_id)
        if not snap and not live:
            continue
        bcols = _business_cols(live_conn, table, key_cols) or _business_cols(
            snap_conn, table, key_cols
        )
        snap_active = {k: r for k, r in snap.items() if _is_active(r)}
        live_active = {k: r for k, r in live.items() if _is_active(r)}
        for k, srow in snap_active.items():
            lrow = live_active.get(k)
            if lrow is None:
                out.append(RestoreChange(table, k, "revive", contested=False))
            elif not all(_val_eq(srow[c], lrow[c]) for c in bcols if c in srow.keys()):
                out.append(
                    RestoreChange(table, k, "change", contested=_updated_at(lrow) > snapshot_ts)
                )
        for k, lrow in live_active.items():
            if k not in snap_active:  # 当前有效、快照里(有效集)没有 → 恢复=移除
                out.append(
                    RestoreChange(
                        table, k, "soft_delete", contested=_updated_at(lrow) > snapshot_ts
                    )
                )
    return out


__all__ = [
    "PROJECT_RESTORE",
    "RestoreSnapshot",
    "RestoreChange",
    "list_snapshots",
    "open_snapshot_db",
    "close_snapshot_db",
    "preview_project_restore",
    "key_cols_for",
]

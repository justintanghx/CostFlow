"""按项目数据恢复(救命功能·owner 第1问·计划 §5/§5.5)—— **写回**引擎(末步前向写)。

# 大白话
:mod:`project_restore` 只**预览**"会改哪些行";本模块按 owner 确认的改动**真的写回**: 把所选项目的行从
当前库改成快照里的样子。**前向写**(经普通事务 → outbox 触发器**自动入队** → LWW 传播到别机), 不绕过同步、
不静默删——别机会把这次恢复当作"该项目的最新真相"按服务器时间排序收敛。

# owner 5 决策(2026-06-26 已定)落地
①陈旧覆盖=**默认跳过**(``contested`` 行由**调用方**过滤掉再传进来, 引擎只写收到的 changes) ②回溯深度=30 份
(快照层的事, 与本引擎无关) ③谁能恢复=有该项目写权限者(权限闸在 UI) ④二次审批=要(确认弹窗在 UI)
⑤PITR=不开(故只能恢复到本地快照时间点)。

# 安全红线(本模块铁律)
- **只动 Lane B 镜像表**(``MIRROR_ENTITIES`` 注册的 27 表 + split_rows)。``cell_state``(Lane A)与任何非镜像表
  **跳过且如实计数上报**(``skipped_lane_a``/``skipped_unknown``), **绝不静默丢**(owner 铁律)。Lane A 当前真库
  0 行, 且其"移除"=硬删无墓碑不跨机传播, 写回机制本质不同 → 留待后续单独增量, 不在 v1 蒙混过关。
- **每项目一个事务, 全有或全无**(``with live_db.transaction()``): 中途任一行写失败 → 整批回滚, 库不留半截。
- **作用域防线**: 带 ``project_id`` 列的表, 写前再核一次该行 ``project_id==project_id`` 才写, 否则跳过上报
  —— 即便上游传进一条别项目的 change 也碰不到别项目数据(纵深防御 owner 最怕的"碾到别人项目")。
- **content_hash 重算**: 写回后该行 content_hash 用 :func:`mirror_write._hash_row_cached`(= 权威可重算口径)
  重算写入, 与 H2 体检守卫一致 → 不留过期指纹。
- **财务**: 写回 = 把财务列原样改成快照值(快照本就是历史真实财务态), 引擎不造数、不算账; 测试以 oracle
  断言"恢复后该项目==快照、别项目逐字节不变"。
"""

from __future__ import annotations

import sqlite3
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple

from . import mirror_write
from .project_restore import RestoreChange, key_cols_for


@dataclass
class RestoreApplyResult:
    """一次写回的结果计数(供 UI 汇报 + 测试断言)。"""

    applied: int = 0  # 实际写回的行数(change/revive/soft_delete 合计)
    by_kind: Dict[str, int] = field(
        default_factory=lambda: {"change": 0, "revive": 0, "soft_delete": 0}
    )
    skipped_lane_a: int = 0  # cell_state 等 Lane A → v1 不写回(如实上报)
    skipped_unknown: int = 0  # 非镜像表(不认识)→ 跳过上报
    skipped_scope: int = 0  # 作用域防线拦下(行 project_id 不匹配)
    skipped_missing: int = 0  # 快照/当前该行已不在(无可写)→ 跳过
    errors: List[str] = field(default_factory=list)


def _columns(conn: sqlite3.Connection, table: str) -> List[str]:
    try:
        return [str(r[1]) for r in conn.execute(f"PRAGMA table_info({table})")]  # r[1]=name
    except sqlite3.Error:
        return []


def _row_get(row: Any, col: str) -> Any:
    """sqlite Row / dict → 取列值(缺列返 None)。"""
    try:
        keys = row.keys()
    except AttributeError:
        keys = set(row) if isinstance(row, dict) else set()
    return row[col] if col in keys else None


def _mirror_tables() -> Dict[str, Tuple[str, ...]]:
    """镜像表名 → 主键列。取自 sync_engine.MIRROR_ENTITIES(Lane B 全集)。取不到 → 空。"""
    try:
        from .sync_engine import MIRROR_ENTITIES

        return {m.table: tuple(m.key_cols) for m in MIRROR_ENTITIES.values()}
    except Exception:  # noqa: BLE001
        return {}


def _key_where(key_cols: Sequence[str]) -> str:
    return " AND ".join(f"{c}=?" for c in key_cols)


def _fetch_by_key(
    conn: sqlite3.Connection, table: str, key_cols: Sequence[str], key: Tuple
) -> Optional[sqlite3.Row]:
    try:
        return conn.execute(
            f"SELECT * FROM {table} WHERE {_key_where(key_cols)}",  # noqa: S608 — table/列来自固定注册表
            tuple(key),
        ).fetchone()
    except sqlite3.Error:
        return None


def _resulting_business(
    biz_cols: Sequence[str],
    write_cols: Sequence[str],
    live_row: Optional[Any],
    snap_row: Optional[Any],
    *,
    is_deleted: int,
) -> Dict[str, Any]:
    """写回后该行的业务列字典(供 content_hash 重算)。

    - 写到库里的列(``write_cols``)取**快照值**; 其余业务列保持**当前值**(live_row, 没有则 None)。
    - ``is_deleted`` 由调用方按操作类型定(change/revive=0, soft_delete=1), 覆盖前面来源。"""
    out: Dict[str, Any] = {}
    for c in biz_cols:
        if c in write_cols and snap_row is not None:
            out[c] = _row_get(snap_row, c)
        else:
            out[c] = _row_get(live_row, c) if live_row is not None else None
    if "is_deleted" in biz_cols:
        out["is_deleted"] = is_deleted
    return out


def _restore_one(
    conn: sqlite3.Connection,
    snap_conn: sqlite3.Connection,
    live_db,
    table: str,
    key_cols: Sequence[str],
    change: RestoreChange,
    now: str,
    biz_cols: Sequence[str],
    num_cols: set,
    project_id: str,
    has_project_col: bool,
    res: RestoreApplyResult,
) -> None:
    """写回一条改动。**必须在已开的事务 conn 内调用**(本函数不自开事务)。

    change → UPDATE 业务列=快照值 + 复活(is_deleted=0); revive → 当前缺则 INSERT 整行、当前软删则 UPDATE 复活;
    soft_delete → UPDATE is_deleted=1。全部顺手重算 content_hash + 刷新 updated_at/revision。"""
    key = tuple(change.key)
    kind = change.kind
    where = _key_where(key_cols)
    live_row = _fetch_by_key(conn, table, key_cols, key)
    snap_row = _fetch_by_key(snap_conn, table, key_cols, key)

    if kind == "soft_delete":
        if live_row is None:  # 当前已无此行 → 无可删
            res.skipped_missing += 1
            return
        if has_project_col and str(_row_get(live_row, "project_id") or "") != str(project_id):
            res.skipped_scope += 1
            return
        new_biz = _resulting_business(biz_cols, (), live_row, None, is_deleted=1)
        chash = mirror_write._hash_row_cached(list(biz_cols), num_cols, new_biz)
        conn.execute(
            f"UPDATE {table} SET is_deleted=1, deleted_at=?, updated_at=?, "  # noqa: S608
            f"revision=COALESCE(revision,0)+1, content_hash=? WHERE {where}",
            (now, now, chash, *key),
        )
        res.applied += 1
        res.by_kind["soft_delete"] += 1
        return

    # change / revive: 目标 = 快照里的那一行(必须存在于快照)。
    if snap_row is None:
        res.skipped_missing += 1
        return
    if has_project_col and str(_row_get(snap_row, "project_id") or "") != str(project_id):
        res.skipped_scope += 1
        return

    snap_cols = set(_columns(snap_conn, table))
    # 只写"既是业务列、快照里又有"的列 → 快照缺的新列(旧 schema 快照)不碰, 不抹当前库的新列值。
    write_cols = [c for c in biz_cols if c in snap_cols and c != "is_deleted"]

    if live_row is None:
        # 当前完全没这行 → INSERT(只插快照里有的列 + 元数据覆盖; 当前库新加的列由 DB 默认值填,
        # 不强塞 None → 避开"快照旧 schema 缺某 NOT NULL 列"把整批回滚)。
        live_set = set(_columns(conn, table))
        insert_cols = [c for c in _columns(conn, table) if c in snap_cols]
        vals: Dict[str, Any] = {c: _row_get(snap_row, c) for c in insert_cols}

        def _override(col: str, v: Any) -> None:
            if col in live_set:
                vals[col] = v
                if col not in insert_cols:
                    insert_cols.append(col)

        _override("updated_at", now)
        _override("revision", 1)
        _override("is_deleted", 0)
        if "deleted_at" in live_set:
            _override("deleted_at", None)
        if "created_at" in live_set and not vals.get("created_at"):
            _override("created_at", now)
        new_biz = _resulting_business(biz_cols, write_cols, None, snap_row, is_deleted=0)
        _override("content_hash", mirror_write._hash_row_cached(list(biz_cols), num_cols, new_biz))
        cols_sql = ", ".join(insert_cols)
        ph = ", ".join("?" for _ in insert_cols)
        conn.execute(
            f"INSERT INTO {table}({cols_sql}) VALUES({ph})",  # noqa: S608 — 列来自固定注册表
            tuple(vals[c] for c in insert_cols),
        )
        res.applied += 1
        res.by_kind["revive"] += 1
        return

    # 当前有这行(可能软删) → UPDATE 业务列=快照值 + 复活。
    new_biz = _resulting_business(biz_cols, write_cols, live_row, snap_row, is_deleted=0)
    chash = mirror_write._hash_row_cached(list(biz_cols), num_cols, new_biz)
    set_parts = [f"{c}=?" for c in write_cols]
    set_vals: List[Any] = [_row_get(snap_row, c) for c in write_cols]
    set_parts += [
        "is_deleted=0",
        "deleted_at=NULL",
        "updated_at=?",
        "revision=COALESCE(revision,0)+1",
    ]
    set_vals.append(now)
    have_chash = "content_hash" in _columns(conn, table)
    if have_chash:
        set_parts.append("content_hash=?")
        set_vals.append(chash)
    conn.execute(
        f"UPDATE {table} SET {', '.join(set_parts)} WHERE {where}",  # noqa: S608
        (*set_vals, *key),
    )
    res.applied += 1
    res.by_kind["revive" if kind == "revive" else "change"] += 1


def apply_restore(
    live_db,
    snap_conn: sqlite3.Connection,
    project_id: str,
    changes: Sequence[RestoreChange],
    *,
    user_name: str = "",
) -> RestoreApplyResult:
    """把 ``changes``(:func:`project_restore.preview_project_restore` 产出、调用方已按决策①过滤掉 contested)
    **写回**当前库。**每项目一个事务、全有或全无**; Lane B 镜像表前向写自动入队 LWW 传播; cell_state(Lane A)
    与非镜像表跳过且如实上报。返回 :class:`RestoreApplyResult`(计数 + 错误)。

    ``user_name`` 暂仅用于将来审计留痕(本 v1 不落审计, UI 二次审批已记录意图)。"""
    res = RestoreApplyResult()
    mirror = _mirror_tables()
    if not changes:
        return res

    # 按表归组, 预算每表的 business_cols / 数值列 / 是否有 project_id 列(免逐行重算)。
    per_table: Dict[str, List[RestoreChange]] = {}
    for ch in changes:
        per_table.setdefault(ch.table, []).append(ch)

    now = str(time.time())
    try:
        with live_db.transaction() as conn:  # 普通事务: outbox 触发器自动入队(不抑制)
            for table, group in per_table.items():
                if table not in mirror:
                    # cell_state(Lane A)单独计; 其余非镜像表 = 不认识。
                    if table == "cell_state":
                        res.skipped_lane_a += len(group)
                    else:
                        res.skipped_unknown += len(group)
                    continue
                key_cols = mirror[table] or key_cols_for(table)
                biz_cols = mirror_write.business_cols(live_db, table, key_cols)
                num_cols = mirror_write._numeric_business_cols(live_db, table)
                has_project_col = "project_id" in set(_columns(conn, table))
                for ch in group:
                    _restore_one(
                        conn,
                        snap_conn,
                        live_db,
                        table,
                        key_cols,
                        ch,
                        now,
                        biz_cols,
                        num_cols,
                        project_id,
                        has_project_col,
                        res,
                    )
    except Exception as e:  # noqa: BLE001 — 整批回滚(全有或全无), 上报错误不静默
        res.errors.append(str(e))
        res.applied = 0
        res.by_kind = {"change": 0, "revive": 0, "soft_delete": 0}
    return res


__all__ = ["RestoreApplyResult", "apply_restore"]

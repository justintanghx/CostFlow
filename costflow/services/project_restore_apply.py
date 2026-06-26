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
- **每项目一个事务, 全有或全无**(``with live_db.transaction()``): 中途任一行写失败 → 整批回滚, 库不留半截;
  回滚则**整份计数重置只留错误**(applied/各 skipped_* 全清), 绝不谎报"部分已处理"。
- **作用域防线(按归属列, 非只认 project_id)**: 写前再核该行归属 == 所选项目才写, 否则 ``skipped_scope`` 上报。
  归属列 = ``project_id``(多数表)/ ``recognized_project_id``(split_rows);判不定归属(无归属列)= 保守跳过不裸写
  —— 即便上游传进别项目的 change 也碰不到别项目数据(纵深防御 owner 最怕的"碾到别人项目")。
- **split_rows 恢复行强制 ``is_user_modified=1``**: 与 ``split_engine.restore_rows`` 同一不变量("恢复行视为
  用户行, 防重拆再删")。否则①outbox 触发器(只对手改行开火)不入队 → 不传播;②下次重拆 ``DELETE WHERE
  is_user_modified=0`` 把恢复行抹掉 → 恢复白做。预览侧已只取手改 split 行(自动行各机由同源重算, 不该恢复)。
- **content_hash 重算**: 写回后该行 content_hash 用 :func:`mirror_write._hash_row_cached`(= 权威可重算口径)
  inline 算入同一条写(缺列取 DB 默认值, 与落库后实际行一致), 与 H2 体检守卫一致 → 不留过期指纹。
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
    skipped_scope: int = 0  # 作用域防线拦下(行归属不匹配 / 判不定归属)
    skipped_missing: int = 0  # 快照/当前该行已不在(无可写)→ 跳过
    errors: List[str] = field(default_factory=list)


@dataclass(frozen=True)
class _TableCtx:
    """某镜像表一次性预算的写回上下文(免逐行重算 schema)。"""

    key_cols: Tuple[str, ...]
    biz_cols: Tuple[str, ...]
    num_cols: frozenset
    live_cols: Tuple[str, ...]
    attr_col: Optional[str]  # 归属列(project_id / recognized_project_id / None=判不定)
    has_deleted_at: bool
    has_content_hash: bool
    has_created_at: bool
    force_user_modified: bool  # split_rows: 写回强制 is_user_modified=1
    col_defaults: Dict[str, Any]  # 列 → DB 默认值(INSERT 缺列时算 content_hash 用)


def _columns(conn: sqlite3.Connection, table: str) -> List[str]:
    try:
        return [str(r[1]) for r in conn.execute(f"PRAGMA table_info({table})")]  # r[1]=name
    except sqlite3.Error:
        return []


def _parse_default(dflt: Any) -> Any:
    """PRAGMA table_info 的 dflt_value(SQL 字面量文本)→ Python 值。NULL/空→None;'x'→x;数字→数。"""
    if dflt is None:
        return None
    s = str(dflt).strip()
    if s.upper() == "NULL" or s == "":
        return None
    if len(s) >= 2 and s[0] == "'" and s[-1] == "'":
        return s[1:-1].replace("''", "'")
    try:
        return int(s)
    except ValueError:
        pass
    try:
        return float(s)
    except ValueError:
        return s


def _column_defaults(conn: sqlite3.Connection, table: str) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    try:
        for r in conn.execute(f"PRAGMA table_info({table})"):  # (cid,name,type,notnull,dflt,pk)
            out[str(r[1])] = _parse_default(r[4])
    except sqlite3.Error:
        pass
    return out


def _attr_col(cols: set) -> Optional[str]:
    """该表的项目归属列。多数表 project_id; split_rows 经 recognized_project_id; 都没有 → None(判不定)。"""
    if "project_id" in cols:
        return "project_id"
    if "recognized_project_id" in cols:
        return "recognized_project_id"
    return None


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
    defaults: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """写回后该行的业务列字典(供 content_hash 重算, 与落库后实际行口径一致)。

    - 写到库里的列(``write_cols``)取**快照值**; 其余业务列保持**当前值**(live_row)。
    - 新增行(live_row=None)且某业务列不在快照 → 取该列 **DB 默认值**(``defaults``, 非 None)→ 与 INSERT
      让 DB 默认值填该列后的实际行一致(否则 None 算的指纹与落库行不符 = 过期)。
    - ``is_deleted`` 由调用方按操作类型定(change/revive=0, soft_delete=1), 覆盖前面来源。"""
    out: Dict[str, Any] = {}
    for c in biz_cols:
        if c in write_cols and snap_row is not None:
            out[c] = _row_get(snap_row, c)
        elif live_row is not None:
            out[c] = _row_get(live_row, c)
        else:
            out[c] = (defaults or {}).get(c)
    if "is_deleted" in biz_cols:
        out["is_deleted"] = is_deleted
    return out


def _scope_ok(row: Any, ctx: _TableCtx, project_id: str, res: RestoreApplyResult) -> bool:
    """归属核验: 行归属==所选项目才放行。判不定归属(无归属列)=保守跳过。不放行则计 skipped_scope。"""
    if ctx.attr_col is None or str(_row_get(row, ctx.attr_col) or "") != str(project_id):
        res.skipped_scope += 1
        return False
    return True


def _meta_set(
    ctx: _TableCtx, now: str, *, is_delete: bool, chash: Optional[str]
) -> Tuple[List[str], List[Any]]:
    """UPDATE 的元数据 SET 片段(按列存在动态拼装, 防写不存在的 deleted_at/content_hash)。"""
    parts: List[str] = ["updated_at=?", "revision=COALESCE(revision,0)+1"]
    vals: List[Any] = [now]
    if ctx.has_deleted_at:
        parts.append("deleted_at=?")
        vals.append(now if is_delete else None)
    if ctx.force_user_modified:
        parts.append("is_user_modified=1")
    if ctx.has_content_hash and chash is not None:
        parts.append("content_hash=?")
        vals.append(chash)
    return parts, vals


def _restore_one(
    conn: sqlite3.Connection,
    snap_conn: sqlite3.Connection,
    table: str,
    ctx: _TableCtx,
    change: RestoreChange,
    now: str,
    project_id: str,
    res: RestoreApplyResult,
) -> None:
    """写回一条改动。**必须在已开的事务 conn 内调用**(本函数不自开事务)。

    change → UPDATE 业务列=快照值 + 复活(is_deleted=0); revive → 当前缺则 INSERT 整行、当前软删则 UPDATE 复活;
    soft_delete → UPDATE is_deleted=1。全部按归属列核作用域 + split_rows 强制 is_user_modified=1 + 重算 content_hash。"""
    key = tuple(change.key)
    kind = change.kind
    where = _key_where(ctx.key_cols)
    live_row = _fetch_by_key(conn, table, ctx.key_cols, key)
    snap_row = _fetch_by_key(snap_conn, table, ctx.key_cols, key)

    if kind == "soft_delete":
        if live_row is None:  # 当前已无此行 → 无可删
            res.skipped_missing += 1
            return
        if not _scope_ok(live_row, ctx, project_id, res):
            return
        new_biz = _resulting_business(ctx.biz_cols, (), live_row, None, is_deleted=1)
        chash = mirror_write._hash_row_cached(list(ctx.biz_cols), set(ctx.num_cols), new_biz)
        sets, vals = ["is_deleted=1"], []
        mp, mv = _meta_set(ctx, now, is_delete=True, chash=chash)
        sets += mp
        vals += mv
        conn.execute(
            f"UPDATE {table} SET {', '.join(sets)} WHERE {where}",  # noqa: S608
            (*vals, *key),
        )
        res.applied += 1
        res.by_kind["soft_delete"] += 1
        return

    # change / revive: 目标 = 快照里的那一行(必须存在于快照)。
    if snap_row is None:
        res.skipped_missing += 1
        return
    if not _scope_ok(snap_row, ctx, project_id, res):
        return

    snap_cols = set(_columns(snap_conn, table))
    # 只写"既是业务列、快照里又有"的列 → 快照缺的新列(旧 schema 快照)不碰, 不抹当前库的新列值。
    write_cols = [c for c in ctx.biz_cols if c in snap_cols and c != "is_deleted"]

    if live_row is None:
        # 当前完全没这行 → INSERT(只插快照里有的列 + 元数据覆盖; 当前库新加的列由 DB 默认值填,
        # 不强塞 None → 避开"快照旧 schema 缺某 NOT NULL 列"把整批回滚)。
        live_set = set(ctx.live_cols)
        insert_cols = [c for c in ctx.live_cols if c in snap_cols]
        vals_d: Dict[str, Any] = {c: _row_get(snap_row, c) for c in insert_cols}

        def _override(col: str, v: Any) -> None:
            if col in live_set:
                vals_d[col] = v
                if col not in insert_cols:
                    insert_cols.append(col)

        _override("updated_at", now)
        _override("revision", 1)
        _override("is_deleted", 0)
        if ctx.has_deleted_at:
            _override("deleted_at", None)
        if ctx.has_created_at and not vals_d.get("created_at"):
            _override("created_at", now)
        if ctx.force_user_modified:
            _override("is_user_modified", 1)
        new_biz = _resulting_business(
            ctx.biz_cols, write_cols, None, snap_row, is_deleted=0, defaults=ctx.col_defaults
        )
        if ctx.has_content_hash:
            _override(
                "content_hash",
                mirror_write._hash_row_cached(list(ctx.biz_cols), set(ctx.num_cols), new_biz),
            )
        cols_sql = ", ".join(insert_cols)
        ph = ", ".join("?" for _ in insert_cols)
        conn.execute(
            f"INSERT INTO {table}({cols_sql}) VALUES({ph})",  # noqa: S608 — 列来自固定注册表
            tuple(vals_d[c] for c in insert_cols),
        )
        res.applied += 1
        res.by_kind["revive"] += 1
        return

    # 当前有这行(可能软删) → UPDATE 业务列=快照值 + 复活。
    new_biz = _resulting_business(ctx.biz_cols, write_cols, live_row, snap_row, is_deleted=0)
    chash = mirror_write._hash_row_cached(list(ctx.biz_cols), set(ctx.num_cols), new_biz)
    sets = [f"{c}=?" for c in write_cols] + ["is_deleted=0"]
    vals = [_row_get(snap_row, c) for c in write_cols]
    mp, mv = _meta_set(ctx, now, is_delete=False, chash=chash)
    sets += mp
    vals += mv
    conn.execute(
        f"UPDATE {table} SET {', '.join(sets)} WHERE {where}",  # noqa: S608
        (*vals, *key),
    )
    res.applied += 1
    res.by_kind["revive" if kind == "revive" else "change"] += 1


def _build_ctx(
    conn: sqlite3.Connection, live_db, table: str, key_cols_hint: Tuple[str, ...]
) -> _TableCtx:
    live_cols = _columns(conn, table)
    live_set = set(live_cols)
    key_cols = tuple(key_cols_hint or key_cols_for(table))
    return _TableCtx(
        key_cols=key_cols,
        biz_cols=tuple(mirror_write.business_cols(live_db, table, key_cols)),
        num_cols=frozenset(mirror_write._numeric_business_cols(live_db, table)),
        live_cols=tuple(live_cols),
        attr_col=_attr_col(live_set),
        has_deleted_at="deleted_at" in live_set,
        has_content_hash="content_hash" in live_set,
        has_created_at="created_at" in live_set,
        force_user_modified=(table == "split_rows" and "is_user_modified" in live_set),
        col_defaults=_column_defaults(conn, table),
    )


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
    与非镜像表跳过且如实上报。返回 :class:`RestoreApplyResult`(计数 + 错误)。整批任一行写失败 → 回滚 +
    计数全清只留错误(不谎报部分已处理)。

    ``user_name`` 暂仅用于将来审计留痕(本 v1 不落审计, UI 二次审批已记录意图)。"""
    res = RestoreApplyResult()
    mirror = _mirror_tables()
    if not changes:
        return res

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
                ctx = _build_ctx(conn, live_db, table, mirror[table])
                for ch in group:
                    _restore_one(conn, snap_conn, table, ctx, ch, now, project_id, res)
    except Exception as e:  # noqa: BLE001 — 整批回滚(全有或全无): 计数全清只留错误, 不谎报部分已处理
        res = RestoreApplyResult()
        res.errors.append(str(e))
    return res


__all__ = ["RestoreApplyResult", "apply_restore"]

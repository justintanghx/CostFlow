"""同步对账 (硬化 C) —— 比对本机与云端每张镜像表的行数, 让「悄悄对不上」看得见。

# 大白话
会计软件最怕的是数据在各台机器之间悄悄分叉了却没人发现。这个对账就是个体检: 把本机每张
同步表的行数, 和云端同表的行数比一比。**对得上=放心; 对不上=红灯**, 提示你先点同步、或哪张表
出了问题。纯只读, 不改任何数据。

注: 比的是「**有效行数**(只数 is_deleted=0, 排除软删 tombstone)」。这样才稳健 —— 各机软删的东西不同、
存量去重(Phase B)会产生大量本机墓碑、服务器保留期到期会清掉云端旧墓碑, 若把墓碑计入两边迟早对不上。
只数「当前有效行」= 用户真正关心的活数据, 与界面展示口径一致。深一层「同数不同内容」(逐表内容指纹)需
服务器函数, 列为后续。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, List, Optional

from ..services.sync_engine import MIRROR_ENTITIES

#: 参与对账的本地/云端同表名 = 12 张镜像表 + 单元格表(车道 A)。两边同名。
RECONCILE_TABLES: tuple[str, ...] = tuple(m.table for m in MIRROR_ENTITIES.values()) + (
    "cell_state",
)


@dataclass(frozen=True)
class TableReconcile:
    table: str
    local: int
    remote: int
    error: str = ""

    @property
    def match(self) -> bool:
        return not self.error and self.local == self.remote

    @property
    def diff(self) -> int:
        return self.local - self.remote


#: 「该上云的子集」额外过滤(裸条件, 不带 WHERE)→ 否则本机不上云的行 vs 云端永远对不上(假红灯)。
#: split_rows 铁律: 只有用户**手动改过的**行(is_user_modified=1)同步; 自动拆分行各机由同源重算、绝不上云。
_LOCAL_COUNT_FILTER = {
    "split_rows": "is_user_modified=1",
}


def _has_is_deleted(db, table: str) -> bool:
    try:
        return "is_deleted" in db._table_columns(table)
    except Exception:
        return False


def _count_clauses(db, table: str) -> List[str]:
    """该表参与对账的过滤条件: 排除软删 tombstone(有该列才加) + 该上云子集额外条件。"""
    clauses: List[str] = []
    if _has_is_deleted(db, table):
        clauses.append("COALESCE(is_deleted,0)=0")
    extra = _LOCAL_COUNT_FILTER.get(table)
    if extra:
        clauses.append(extra)
    return clauses


def _local_count(db, table: str) -> int:
    clauses = _count_clauses(db, table)
    where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    row = db.fetchone(f"SELECT COUNT(*) AS n FROM {table} {where}")  # noqa: S608 — 片段来自固定白名单
    return int(row["n"]) if row else 0


def reconcile(
    cloud,
    db,
    *,
    tables: tuple[str, ...] = RECONCILE_TABLES,
    progress: Optional[Callable[[str], None]] = None,
) -> List[TableReconcile]:
    """逐表比对本机行数 vs 云端行数。未配置/未登录 → 抛 RuntimeError 由调用方提示先登录。

    单表查询失败(如该表云端不存在)只记到该行的 ``error``, 不连累其余表。"""
    if not (getattr(cloud, "is_configured", False) and getattr(cloud, "is_logged_in", False)):
        raise RuntimeError("请先登录云端账号再对账")
    progress = progress or (lambda m: None)
    out: List[TableReconcile] = []
    for t in tables:
        progress(f"对账 {t} …")
        try:
            local = _local_count(db, t)
        except Exception as e:  # noqa: BLE001 — 本地表缺失等
            out.append(TableReconcile(t, 0, 0, error=f"本地: {e}"))
            continue
        try:
            # 云端同口径: 也只数有效行(排除墓碑), 否则本机已排墓碑、云端含墓碑 → 永远对不上。
            remote = cloud.remote_count(t, exclude_deleted=_has_is_deleted(db, t))
        except Exception as e:  # noqa: BLE001 — 云端表缺失/网络
            out.append(TableReconcile(t, local, 0, error=f"云端: {e}"))
            continue
        out.append(TableReconcile(t, local, remote))
    return out


def summarize(results: List[TableReconcile]) -> tuple[int, int]:
    """(对得上的表数, 对不上/出错的表数)。"""
    ok = sum(1 for r in results if r.match)
    return ok, len(results) - ok


__all__ = ["TableReconcile", "RECONCILE_TABLES", "reconcile", "summarize"]

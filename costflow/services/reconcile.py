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

from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional

from ..master_data_sync import LOCAL_ORG_ID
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
            # 云端同口径: 也只数有效行(排除墓碑)+ split_rows 只数手动行(审计 A5), 否则永远对不上。
            remote = cloud.remote_count(
                t,
                exclude_deleted=_has_is_deleted(db, t),
                user_modified_only=(t in _LOCAL_COUNT_FILTER),
            )
        except Exception as e:  # noqa: BLE001 — 云端表缺失/网络
            out.append(TableReconcile(t, local, 0, error=f"云端: {e}"))
            continue
        out.append(TableReconcile(t, local, remote))
    return out


def summarize(results: List[TableReconcile]) -> tuple[int, int]:
    """(对得上的表数, 对不上/出错的表数)。"""
    ok = sum(1 for r in results if r.match)
    return ok, len(results) - ok


# ===========================================================================
# 内容对账(同步根治 第2层)—— 比内容不只比条数, 抓「同数不同内容」
# ---------------------------------------------------------------------------
# 条数对账只能发现「行数不一样」; owner 最担心的是「某人改了内容没上云、条数没变」→ 条数对账照样亮绿。
# 本层逐镜像表取 (主键 + 版本号 revision) 两边对集合, 精确指出: 仅本地有(推漏/缺触发器)、仅云端有
# (拉漏/水位线)、两边都有但版本不同(= **同数不同内容**)。revision 是干净的跨机内容指纹: 本地每次内容
# 变更 revision+1, push 把它原样带上云、pull 又原样写回本地 → 同一逻辑版本两边 revision 必相等; 改了没推
# = 本地 revision 比云端高 → 立刻抓到。
#
# split_rows 特例: 它的 revision 被 _insert_split_row(INSERT OR REPLACE)重置、updated_at 被服务器重盖,
# 两者都不是稳定跨机指纹 → 只比「主键在不在」(抓手动行漏推/别机删), 不比版本(内容级编辑由既有 LWW 专用
# 通道 + 条数对账兜底)。这是有意的窄限制, 已在 OUTBOX_SKIP_ENTITIES 处说明。
# ===========================================================================

#: 这些实体只比「主键存在性」, 不比版本(见上 split_rows 说明)。
_PRESENCE_ONLY_ENTITIES = {"split_row"}


@dataclass(frozen=True)
class ContentReconcile:
    """一张镜像表的内容对账结果。``match`` 为真 = 两边逐行内容一致。"""

    table: str
    entity_type: str
    local_only: List[str] = field(default_factory=list)  # 仅本地有(推漏/缺触发器)
    remote_only: List[str] = field(default_factory=list)  # 仅云端有(拉漏/水位线)
    rev_mismatch: List[str] = field(default_factory=list)  # 两边都有、版本不同(同数不同内容)
    error: str = ""

    @property
    def match(self) -> bool:
        return not self.error and not (
            self.local_only or self.remote_only or self.rev_mismatch
        )

    @property
    def diverged(self) -> int:
        return len(self.local_only) + len(self.remote_only) + len(self.rev_mismatch)


def _local_fingerprints(db, etype: str, mirror) -> Dict[str, str]:
    """本地某镜像表的 {主键 → 版本指纹}(只数有效行; split_rows 仅手动行、指纹留空只比存在性)。"""
    key_cols = list(mirror.key_cols)
    presence_only = etype in _PRESENCE_ONLY_ENTITIES
    select_cols = key_cols + ([] if presence_only else ["revision"])
    clauses = ["org_id = ?"]
    params: List[object] = [LOCAL_ORG_ID]
    if _has_is_deleted(db, mirror.table):
        clauses.append("COALESCE(is_deleted,0)=0")
    extra = _LOCAL_COUNT_FILTER.get(mirror.table)
    if extra:
        clauses.append(extra)
    sql = (
        f"SELECT {', '.join(select_cols)} FROM {mirror.table} "  # noqa: S608 — 列/表来自固定 registry
        f"WHERE {' AND '.join(clauses)}"
    )
    out: Dict[str, str] = {}
    for r in db.fetchall(sql, params):
        key = ":".join(str(r[c]) for c in key_cols)
        out[key] = "" if presence_only else str(r["revision"])
    return out


def _remote_fingerprints(cloud, etype: str, mirror) -> Dict[str, str]:
    """云端某镜像表的 {主键 → 版本指纹}(分页只取主键+revision+is_deleted, 滤掉软删)。"""
    key_cols = list(mirror.key_cols)
    presence_only = etype in _PRESENCE_ONLY_ENTITIES
    # ★审计 A5: split_rows 本地只数手动行(_LOCAL_COUNT_FILTER), 云端必须**同口径**只数 is_user_modified=1,
    # 否则云端的自动行(撤销手动行后推上去的自动内容)/旧手动孤儿与本地对不上 = 永久假红灯。
    user_mod_only = mirror.table in _LOCAL_COUNT_FILTER
    cols = key_cols + ["is_deleted"] + ([] if presence_only else ["revision"])
    if user_mod_only and "is_user_modified" not in cols:
        cols = cols + ["is_user_modified"]
    out: Dict[str, str] = {}
    # order_by=主键 → 分页全序稳定(否则 >1000 行的表跨页跳/重行造成假分叉, 评审 REAL#3/#7/#8)。
    for r in cloud.pull_rows_columns(mirror.table, 0.0, cols, order_by=tuple(key_cols)):
        if int(r.get("is_deleted") or 0) != 0:
            continue  # 只数有效行(与本地同口径)
        if user_mod_only and int(r.get("is_user_modified") or 0) != 1:
            continue  # 与本地 is_user_modified=1 口径对称, 不数自动行
        key = ":".join(str(r.get(c)) for c in key_cols)
        out[key] = "" if presence_only else str(r.get("revision"))
    return out


def content_reconcile(
    cloud,
    db,
    *,
    progress: Optional[Callable[[str], None]] = None,
) -> List[ContentReconcile]:
    """逐镜像表比**内容**(主键+revision 集合差), 抓「同数不同内容」。未配置/未登录 → 抛 RuntimeError。

    单表失败(云端无此表/网络)只记到该表 ``error``, 不连累其余。"""
    if not (getattr(cloud, "is_configured", False) and getattr(cloud, "is_logged_in", False)):
        raise RuntimeError("请先登录云端账号再对账")
    progress = progress or (lambda m: None)
    # 复用源数据指纹的成熟哈希助手(不另造): 先比整表集合哈希, 不一致再 set-diff 定位。
    from .source_versioning import collection_hash

    out: List[ContentReconcile] = []
    for etype, mirror in MIRROR_ENTITIES.items():
        progress(f"内容对账 {mirror.table} …")
        try:
            local = _local_fingerprints(db, etype, mirror)
        except Exception as e:  # noqa: BLE001 — 本地表缺失等
            out.append(ContentReconcile(mirror.table, etype, error=f"本地: {e}"))
            continue
        try:
            remote = _remote_fingerprints(cloud, etype, mirror)
        except Exception as e:  # noqa: BLE001 — 云端表缺失/网络
            out.append(ContentReconcile(mirror.table, etype, error=f"云端: {e}"))
            continue
        if collection_hash(local) == collection_hash(remote):
            out.append(ContentReconcile(mirror.table, etype))  # 整表一致, 免逐键
            continue
        lset, rset = set(local), set(remote)
        local_only = sorted(lset - rset)
        remote_only = sorted(rset - lset)
        rev_mismatch = sorted(k for k in (lset & rset) if local[k] != remote[k])
        out.append(
            ContentReconcile(
                mirror.table,
                etype,
                local_only=local_only,
                remote_only=remote_only,
                rev_mismatch=rev_mismatch,
            )
        )
    return out


def summarize_content(results: List[ContentReconcile]) -> tuple[int, int]:
    """(逐行一致的表数, 分叉/出错的表数)。"""
    ok = sum(1 for r in results if r.match)
    return ok, len(results) - ok


__all__ = [
    "TableReconcile",
    "RECONCILE_TABLES",
    "reconcile",
    "summarize",
    "ContentReconcile",
    "content_reconcile",
    "summarize_content",
]

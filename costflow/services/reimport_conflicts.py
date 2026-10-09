"""R2 重导取数正确性·缺口B —— 源改 vs 用户手改 冲突分诊(owner D6)。

# 治什么病
重导数据源时, 一笔**身份不变**(有 request 单号 → record_key 不变)的流程, 其金额/状态/成本码/项目等
源值可能变了。今天 replace_source 直接用新源值覆盖底层流程行, 用户的手改(手改拆分行 / 单元格覆盖)虽
**仍保留**(is_user_modified 不被删), 但**软件从不告诉用户**"你手改过的这笔, 源现在变了" → 用户可能
拿着和新源对不上的旧手改不自知。本模块在重导时把这种"源改 ∩ 用户改过"检出, 写 conflict_log 待复核。

# owner D6 两类列
- **事实列**(amount/status): 客观事实, 源说了算、驱动实时重算; 用户改过此流程 → **强制复核**(金额/状态
  变了, 手改的拆分很可能要重新分)。
- **解释列**(成本码/项目): 人工判断, 用户手改**继续胜出不被覆盖**; 但源变了要**醒目告知**"源现在 X、你设 Y"。

# 设计(复用不重建)
- 纯检测函数 :func:`diagnose_conflicts` 无副作用、可单测; 落库 :func:`record_conflicts` 复用现成
  ``ConflictLogDAO.append`` + ``has_unresolved`` 去重(一个流程只留一条未处理, 防重导反复膨胀)。
- "用户改过"判据由调用方传入(``has_user_data``), 接 ``flow_identity.record_ids_with_user_data``
  = cell_state ∪ 手改拆分行 —— 故**真正覆盖 owner 在用的手改拆分行**, 而非只认空的 cell_state。
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any

from costflow.schema import _norm_amount, _record_key_part, record_id_for_key

#: 事实列(源说了算·驱动重算): field → 中文标签。用户改过 → 强制复核。
FACT_FIELDS: dict[str, str] = {"amount": "金额", "status": "流程状态"}

#: 解释列(用户手改胜出·但告知源变): field → 中文标签。
INTERP_FIELDS: dict[str, str] = {
    "sw_cost_code": "成本码",
    "desc_cost_code": "成本码(描述)",
    "sw_project_addr": "项目地址",
    "desc_project_addr": "项目地址(描述)",
}

_LABELS: dict[str, str] = {**FACT_FIELDS, **INTERP_FIELDS}


@dataclass
class ReimportConflict:
    """一笔"源改 ∩ 用户改过"的冲突。``kind='fact'`` 强制复核; ``'interp'`` 手改胜出但告知。"""

    record_key: str
    kind: str  # 'fact' | 'interp'
    changed: dict[str, tuple[Any, Any]]  # field → (旧源值, 新源值)


def _norm(field_key: str, v: Any) -> str:
    """金额按 _norm_amount 归一(6200==6200.0, 防假变); 其余文本 trim/折叠/casefold。"""
    return _norm_amount(v) if field_key == "amount" else _record_key_part(v)


def _changed(old: dict[str, Any], new: dict[str, Any], fields: Iterable[str]) -> dict[str, tuple[Any, Any]]:
    out: dict[str, tuple[Any, Any]] = {}
    for f in fields:
        ov, nv = old.get(f), new.get(f)
        if _norm(f, ov) != _norm(f, nv):
            out[f] = (ov, nv)
    return out


def diagnose_conflicts(
    prev_rows: Iterable[dict[str, Any]],
    new_rows: Iterable[dict[str, Any]],
    has_user_data: Callable[[int], bool],
) -> list[ReimportConflict]:
    """对**两侧都在**(身份不变)且**用户改过**的流程, 检出事实/解释列的源值变化。

    只看 record_key 同时在 prev 和 new 的流程(身份稳定者); 改了身份的无单号流程归 R1 迁移, 不在此列。
    事实列变 → kind='fact'(强制复核, 优先); 仅解释列变 → kind='interp'(手改胜出但告知)。"""
    prev_by = {str(r.get("record_key") or ""): r for r in prev_rows}
    new_by = {str(r.get("record_key") or ""): r for r in new_rows}
    conflicts: list[ReimportConflict] = []
    for rk in sorted(set(prev_by) & set(new_by)):
        if not rk or not has_user_data(record_id_for_key(rk)):
            continue
        old, new = prev_by[rk], new_by[rk]
        fact = _changed(old, new, FACT_FIELDS)
        if fact:
            conflicts.append(ReimportConflict(rk, "fact", fact))
            continue
        interp = _changed(old, new, INTERP_FIELDS)
        if interp:
            conflicts.append(ReimportConflict(rk, "interp", interp))
    return conflicts


def _summarize(changed: dict[str, tuple[Any, Any]]) -> str:
    return "; ".join(
        f"{_LABELS.get(f, f)} {ov}→{nv}" for f, (ov, nv) in changed.items()
    )


def record_conflicts(db, conflicts: Iterable[ReimportConflict]) -> int:
    """把冲突写入 conflict_log(复用现成箱)。一个流程已有未处理冲突则跳过(去重)。返回新写条数。"""
    from costflow.db import ConflictLogDAO

    dao = ConflictLogDAO(db)
    n = 0
    for c in conflicts:
        if dao.has_unresolved("flow_transaction", c.record_key):
            continue  # 去重: 同一流程只留一条未处理, 防重导反复膨胀(同 Lane A 护栏)
        remote = _summarize(c.changed)
        local = (
            "你手改过此流程(拆分行/单元格), 源已变请复核"
            if c.kind == "fact"
            else "你手改的识别值保持不变(源已变, 仅告知)"
        )
        dao.append(
            entity_type="flow_transaction",
            entity_key=c.record_key,
            field_key=next(iter(c.changed)),
            local_value=local,
            remote_value=remote,
            payload={
                "reimport_kind": c.kind,
                "changed": {f: {"old": ov, "new": nv} for f, (ov, nv) in c.changed.items()},
            },
        )
        n += 1
    return n


def adopt_source(db, record_key: str, changed_fields: Iterable[str]) -> int:
    """R3「采用源值」(owner D6·重导冲突专用·最安全): 清除该流程在**变化字段**上的用户单格手改
    (``cell_state`` 覆盖), 让重导的源值生效。返回清掉的覆盖行数。

    红线(最安全): ① 只删 ``record_id × 变化列`` 且 ``is_user_modified=1`` 的 cell_state 覆盖(解释列冲突如
    成本码/项目 → 删掉用户覆盖后源值显出); ② **绝不碰手改拆分行**(``split_rows`` 是用户的金额分配, 太重不
    自动删 —— 事实列冲突=金额变, 用户应在网格自行重分, 冲突已提醒); ③ 列名不匹配则清 0(安全空操作, 不误删)。
    复用 R1 ``flow_identity._migrate_one`` 的 cell_state 清除口径(DELETE)。

    注: cell_state 删除经 Lane A **不跨机传播**(同 R1 既有行为; 生产 cell_state ~0 行故影响极小;
    S5 cell_state 迁镜像 flag 启用后可改进为软删墓碑传播)。调用方负责删后 recalc/刷新视图。
    """
    rid = record_id_for_key(str(record_key or ""))
    cols = [str(f) for f in changed_fields if str(f).strip()]
    if not rid or not cols:
        return 0
    placeholders = ",".join("?" for _ in cols)
    n = 0
    with db.transaction() as conn:
        cur = conn.execute(
            f"DELETE FROM cell_state WHERE record_id=? AND is_user_modified=1 "  # noqa: S608 — placeholders 仅 '?'
            f"AND column IN ({placeholders})",
            (rid, *cols),
        )
        try:
            n = int(cur.rowcount or 0)
        except (TypeError, ValueError):
            n = 0
    return n


__all__ = [
    "FACT_FIELDS",
    "INTERP_FIELDS",
    "ReimportConflict",
    "diagnose_conflicts",
    "record_conflicts",
    "adopt_source",
]

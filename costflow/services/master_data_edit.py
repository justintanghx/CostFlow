"""主数据(标准项目 / 标准供应商)编辑的纯逻辑 + Excel 导入封装。

从原 ``views/master_data_dialog.py`` 抽出, 供「项目信息视角 / 供应商视角」内联编辑复用,
**不依赖 PyQt**, 便于单元测试。

owner 数据模型(2026-06-07): 一切识别/汇总关联的核心是「名称」本身, 项目编号 / Vendor ID
只是附庸在名称上的标签。因此**名称必须唯一**: 完全同名(strip 后精确相同)强制阻止保存。

``compute_master_save_plan`` 是纯函数(哪些行 upsert / 哪些 soft-delete), 便于不带 Qt 测试。
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Iterable, List, Sequence, Tuple

# Sxxxx-NN, NN != 00 → child of Sxxxx-00 (mirrors project_map id convention).
_ID_CHILD = re.compile(r"^([A-Za-z0-9]+)-(\d+)$")


def derive_parent_id(project_id: str) -> str:
    """The parent project id implied by a child id (``S0069-01`` → ``S0069-00``);
    empty string for a parent / unrecognised id."""
    m = _ID_CHILD.match(str(project_id or "").strip())
    if m and int(m.group(2)) != 0:
        return f"{m.group(1)}-00"
    return ""


def row_parent_id(row) -> str:
    """Effective parent id for a ``cloud_project_master`` row: the explicit
    override stored in ``raw_json`` if present, else derived from the id."""
    try:
        raw = row["raw_json"]
    except (KeyError, IndexError, TypeError):
        raw = None
    if raw:
        try:
            data = json.loads(raw)
            if isinstance(data, dict) and "parent_id" in data:
                return str(data.get("parent_id") or "")
        except (ValueError, TypeError):
            pass
    try:
        number = row["project_number"]
    except (KeyError, IndexError, TypeError):
        try:
            number = row["project_id"]
        except (KeyError, IndexError, TypeError):
            return ""
    try:
        return derive_parent_id(str(number or ""))
    except (KeyError, IndexError, TypeError):
        return ""


@dataclass
class MasterSavePlan:
    upserts: List[Tuple[str, str]] = field(default_factory=list)  # (id, name)
    deletes: List[str] = field(default_factory=list)  # ids removed from the table


def compute_master_save_plan(
    original_ids: Sequence[str], rows: Sequence[Sequence[str]]
) -> MasterSavePlan:
    """Diff the edited table against what was loaded.

    ``rows`` = current rows in the table; ``row[0]`` is the id, ``row[1]`` the
    name (rows may carry extra columns, e.g. 子行). Every row with a non-empty
    id is upserted; any originally-loaded id no longer present is soft-deleted.
    """
    current = {str(r[0]).strip() for r in rows if str(r[0]).strip()}
    upserts = [(str(r[0]).strip(), str(r[1]).strip()) for r in rows if str(r[0]).strip()]
    deletes = [str(i).strip() for i in original_ids if str(i).strip() not in current]
    return MasterSavePlan(upserts=upserts, deletes=deletes)


def validate_rows(rows: Sequence[Sequence[str]]) -> List[str]:
    """Return human-readable problems blocking save: 空编号 / 重复编号 / **重复名称**。

    名称是识别关联的核心键(owner) → 完全同名(strip 后精确相同)强制阻止。
    """
    problems: List[str] = []
    ids = [str(r[0]).strip() for r in rows]
    if any(not i for i in ids):
        problems.append("有行的编号为空，请填写或删除该行。")
    seen, dups = set(), set()
    for i in ids:
        if not i:
            continue
        if i in seen:
            dups.add(i)
        seen.add(i)
    if dups:
        problems.append("编号重复：" + "、".join(sorted(dups)))
    # 名称唯一(强阻): 名称是关联核心, 不允许一模一样的同名。
    names = [str(r[1]).strip() for r in rows if len(r) > 1]
    seen_n, dup_n = set(), set()
    for n in names:
        if not n:
            continue
        if n in seen_n:
            dup_n.add(n)
        seen_n.add(n)
    if dup_n:
        problems.append("名称重复（不允许完全同名）：" + "、".join(sorted(dup_n)))
    return problems


def name_conflict(
    new_name: str, existing_names: Iterable[str], *, ignore: Iterable[str] = ()
) -> bool:
    """新名称是否与现有名称(集合)**完全相同**(strip 后精确匹配)。

    ``ignore`` 里的名称(strip 后)被排除(用于"改这一行时不和自己冲突")。空名称不算冲突。
    """
    target = str(new_name or "").strip()
    if not target:
        return False
    ignore_set = {str(x or "").strip() for x in ignore}
    for existing in existing_names:
        e = str(existing or "").strip()
        if e and e == target and e not in ignore_set:
            return True
    return False


def import_master_from_excel(dao, org_id: str, path: str, mode: str):
    """读取一个含 Project / Vendor 工作表的 Excel 并导入主数据(合并/覆盖)。

    非 Qt 封装: 解析 + 调 ``master_data_sync.import_master_indexes``。
    返回 ``(projects_index, vendors_index, MasterImportResult)``; 若两表皆空, 第三项为 ``None``。
    """
    from costflow.master_data_sync import import_master_indexes
    from costflow.project_map import load_projects, load_vendors

    projects = load_projects(path, "")
    vendors = load_vendors(path, "")
    if not projects.all and not vendors.all:
        return projects, vendors, None
    result = import_master_indexes(dao, org_id, projects, vendors, mode=mode)
    return projects, vendors, result

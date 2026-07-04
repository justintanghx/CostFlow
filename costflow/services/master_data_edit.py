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
import uuid
from dataclasses import dataclass, field
from typing import Iterable, List, Literal, Optional, Sequence, Tuple

from ..db import Database, MasterDataMirrorDAO
from ..master_data_sync import LOCAL_ORG_ID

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


@dataclass(frozen=True)
class ProjectMasterRecord:
    project_id: str
    project_number: str
    project_name: str
    explicit_parent: Optional[str] = None

    @classmethod
    def from_row(cls, row) -> "ProjectMasterRecord":
        project_id = str(row["project_id"] or "").strip()
        explicit_parent: Optional[str] = None
        raw = row["raw_json"] if row is not None else None
        if raw:
            try:
                payload = json.loads(raw)
            except (TypeError, ValueError):
                payload = {}
            if isinstance(payload, dict) and "parent_id" in payload:
                explicit_parent = str(payload.get("parent_id") or "")
        return cls(
            project_id=project_id,
            project_number=(
                str(row["project_number"] if row["project_number"] is not None else project_id).strip()
            ),
            project_name=str(row["project_name"] or ""),
            explicit_parent=explicit_parent,
        )


@dataclass(frozen=True)
class VendorMasterRecord:
    vendor_id: str
    vendor_number: str
    vendor_name: str
    scope_of_work: str = ""

    @classmethod
    def from_row(cls, row) -> "VendorMasterRecord":
        vendor_id = str(row["vendor_id"] or "").strip()
        return cls(
            vendor_id=vendor_id,
            vendor_number=(
                str(row["vendor_number"] if row["vendor_number"] is not None else vendor_id).strip()
            ),
            vendor_name=str(row["vendor_name"] or ""),
            scope_of_work=str(row["scope_of_work"] or ""),
        )


@dataclass(frozen=True)
class ProjectMasterEditRequest:
    project_id: str
    col_key: str
    new_value: str


@dataclass(frozen=True)
class VendorMasterEditRequest:
    vendor: VendorMasterRecord
    col_key: str
    new_value: str


@dataclass(frozen=True)
class MasterDataEditResult:
    entity_type: Literal["project_master", "vendor_master"]
    entity_id: str
    refresh_policy: Literal["full", "grid"]
    changed: bool = True
    reload_master_indexes: bool = False
    display_name: str = ""


class MasterDataEditError(Exception):
    """Base class for recoverable master-data edit failures."""


class MasterDataNotFoundError(MasterDataEditError):
    """The target row no longer exists."""


class MasterDataUnsupportedEditError(MasterDataEditError):
    """The controller asked for an unsupported master-data field edit."""


class MasterDataUserError(MasterDataEditError):
    """A user-facing validation or workflow message."""

    def __init__(self, message: str, *, level: Literal["warning", "info"] = "warning"):
        super().__init__(message)
        self.message = message
        self.level = level


class MasterDataEditService:
    """Qt-free use-case service for project/vendor master-data edits."""

    def __init__(self, db: Database, *, org_id: str = LOCAL_ORG_ID):
        self.db = db
        self.org_id = org_id
        self.dao = MasterDataMirrorDAO(db)

    def save_project_field(self, request: ProjectMasterEditRequest) -> MasterDataEditResult:
        project_id = str(request.project_id or "").strip()
        current = self._project_record(project_id)
        if current is None:
            raise MasterDataNotFoundError(project_id)

        value = str(request.new_value or "").strip()
        rows = list(self.dao.list_projects(self.org_id))
        if request.col_key == "project_info_project_name":
            others = [
                str(row["project_name"] or "") for row in rows if str(row["project_id"]) != project_id
            ]
            if name_conflict(value, others):
                raise MasterDataUserError(f"Project name {value} already exists.")
            self.dao.upsert_project(
                self.org_id,
                current.project_id,
                value,
                current.explicit_parent,
            )
            return MasterDataEditResult(
                entity_type="project_master",
                entity_id=current.project_id,
                refresh_policy="full",
                display_name=value,
            )
        if request.col_key == "project_info_is_sub_row":
            is_child = value == "子行"
            parent = (derive_parent_id(current.project_number) or "__child__") if is_child else ""
            self.dao.upsert_project(self.org_id, current.project_id, current.project_name, parent)
            return MasterDataEditResult(
                entity_type="project_master",
                entity_id=current.project_id,
                refresh_policy="full",
                display_name=current.project_name,
            )
        if request.col_key == "project_info_project_id":
            if value == current.project_number:
                return MasterDataEditResult(
                    entity_type="project_master",
                    entity_id=current.project_id,
                    refresh_policy="grid",
                    changed=False,
                    display_name=current.project_name,
                )
            if value and any(
                str(row["project_number"] or "") == value
                for row in rows
                if str(row["project_id"]) != project_id
            ):
                raise MasterDataUserError(f"Project number {value} already exists.")
            self.dao.update_project_number(self.org_id, current.project_id, value)
            return MasterDataEditResult(
                entity_type="project_master",
                entity_id=current.project_id,
                refresh_policy="grid",
                reload_master_indexes=True,
                display_name=current.project_name,
            )
        raise MasterDataUnsupportedEditError(request.col_key)

    def save_vendor_field(self, request: VendorMasterEditRequest) -> MasterDataEditResult:
        current = request.vendor
        value = str(request.new_value or "").strip()
        rows = list(self.dao.list_vendors(self.org_id))
        vendor_id = str(current.vendor_id or "").strip()

        if not vendor_id and request.col_key in {"vendor_id", "supplier_name"}:
            new_vendor_id = f"vendor-{uuid.uuid4().hex}"
            if request.col_key == "vendor_id":
                if not value:
                    return MasterDataEditResult(
                        entity_type="vendor_master",
                        entity_id="",
                        refresh_policy="grid",
                        changed=False,
                    )
                if self._vendor_number_exists(value, rows):
                    raise MasterDataUserError(f"Vendor number {value} already exists.")
                self.dao.upsert_vendor(self.org_id, new_vendor_id, "", vendor_number=value)
                return MasterDataEditResult(
                    entity_type="vendor_master",
                    entity_id=new_vendor_id,
                    refresh_policy="full",
                    display_name="",
                )
            if not value:
                return MasterDataEditResult(
                    entity_type="vendor_master",
                    entity_id="",
                    refresh_policy="grid",
                    changed=False,
                )
            if name_conflict(value, [str(row["vendor_name"] or "") for row in rows]):
                raise MasterDataUserError(f"Vendor name {value} already exists.")
            self.dao.upsert_vendor(
                self.org_id,
                new_vendor_id,
                value,
                vendor_number=current.vendor_number,
            )
            return MasterDataEditResult(
                entity_type="vendor_master",
                entity_id=new_vendor_id,
                refresh_policy="full",
                display_name=value,
            )

        if not vendor_id and request.col_key != "vendor_id":
            if value:
                raise MasterDataUserError("Please fill Vendor ID first.", level="info")
            return MasterDataEditResult(
                entity_type="vendor_master",
                entity_id="",
                refresh_policy="grid",
                changed=False,
            )

        if request.col_key == "supplier_name":
            others = [
                str(row["vendor_name"] or "") for row in rows if str(row["vendor_id"]) != vendor_id
            ]
            if name_conflict(value, others):
                raise MasterDataUserError(f"Vendor name {value} already exists.")
            self.dao.upsert_vendor(self.org_id, vendor_id, value)
            return MasterDataEditResult(
                entity_type="vendor_master",
                entity_id=vendor_id,
                refresh_policy="full",
                display_name=value,
            )
        if request.col_key == "vendor_id":
            if value == current.vendor_number:
                return MasterDataEditResult(
                    entity_type="vendor_master",
                    entity_id=vendor_id,
                    refresh_policy="grid",
                    changed=False,
                    display_name=current.vendor_name,
                )
            if value and any(
                str(row["vendor_number"] or "") == value
                for row in rows
                if str(row["vendor_id"]) != vendor_id
            ):
                raise MasterDataUserError(f"Vendor number {value} already exists.")
            self.dao.update_vendor_number(self.org_id, vendor_id, value)
            return MasterDataEditResult(
                entity_type="vendor_master",
                entity_id=vendor_id,
                refresh_policy="grid",
                reload_master_indexes=True,
                display_name=current.vendor_name,
            )
        if request.col_key == "vendor_scope_of_work":
            self.dao.set_vendor_scope(self.org_id, vendor_id, value)
            return MasterDataEditResult(
                entity_type="vendor_master",
                entity_id=vendor_id,
                refresh_policy="full",
                display_name=current.vendor_name,
            )
        raise MasterDataUnsupportedEditError(request.col_key)

    def _project_record(self, project_id: str) -> Optional[ProjectMasterRecord]:
        row = next(
            (
                item
                for item in self.dao.list_projects(self.org_id)
                if str(item["project_id"] or "").strip() == project_id
            ),
            None,
        )
        return ProjectMasterRecord.from_row(row) if row is not None else None

    @staticmethod
    def _vendor_number_exists(number: str, rows) -> bool:
        return any(str(row["vendor_number"] or "") == number for row in rows)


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

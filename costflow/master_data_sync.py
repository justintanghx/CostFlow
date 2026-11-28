"""Master-data mirror sync and flow recognition cache services.

Phase 3 intentionally reuses ``project_map`` for all Project/Vendor matching
rules. This module only adapts those resolvers to local SQLite mirror/cache
writes.
"""

from __future__ import annotations

import json
import os
import uuid
from dataclasses import dataclass
from typing import Dict, Iterable, List, Mapping, Optional

from .cost_logic import participates_in_cost_summary
from .db import Database, MasterDataMirrorDAO
from .project_map import (
    ProjectIndex,
    ProjectResolution,
    ProjectResolver,
    VendorIndex,
    VendorResolution,
    VendorResolver,
    make_project,
    make_vendor,
)
from .schema import Record

LOCAL_ORG_ID = "local"


def _normalized_project_name(value: object) -> str:
    return " ".join(str(value or "").casefold().split())


def _unique_projects_by_name(rows: Iterable[object]) -> dict[str, object]:
    by_name: dict[str, object] = {}
    for row in rows:
        try:
            name = row["project_name"]
        except (KeyError, IndexError, TypeError):
            name = getattr(row, "name", "")
        key = _normalized_project_name(name)
        if not key:
            continue
        if key in by_name:
            raise ValueError(f"project_name_ambiguous:{key}")
        by_name[key] = row
    return by_name


def _validated_incoming_projects(project_index) -> list[tuple[str, object]]:
    incoming: list[tuple[str, object]] = []
    seen: set[str] = set()
    for project in getattr(project_index, "all", []):
        key = _normalized_project_name(getattr(project, "name", ""))
        if not key:
            raise ValueError("project_name_required")
        if key in seen:
            raise ValueError(f"project_name_duplicate_in_import:{key}")
        seen.add(key)
        incoming.append((key, project))
    return incoming


def load_projects_from_db(db: Database, org_id: str = LOCAL_ORG_ID) -> ProjectIndex:
    """Build a ``ProjectIndex`` from the local ``cloud_project_master`` table.

    Step 0 (主数据内嵌): the DB is the source of truth for recognition — the
    standard Project list ships in the exe and is edited in-app, not read from
    xlsx. Rows are reconstructed via :func:`project_map.make_project` so they
    match exactly what the xlsx loader produced. Soft-deleted rows are skipped.
    """
    rows = db.fetchall(
        "SELECT m.project_id,m.project_number,m.project_name,m.raw_json,p.show_in_cost_summary,p.cost_owner "
        "FROM cloud_project_master m LEFT JOIN cloud_project_profile p "
        "ON p.org_id=m.org_id AND p.project_id=m.project_id AND COALESCE(p.is_deleted,0)=0 "
        "WHERE m.org_id=? AND COALESCE(m.is_deleted,0)=0 "
        "ORDER BY COALESCE(m.project_number,m.project_id),m.project_name",
        (org_id,),
    )
    projects = []
    for row in rows:
        pid = str(row["project_id"] or "").strip()
        project_number = str(row["project_number"] if row["project_number"] is not None else pid)
        project_number = project_number.strip()
        name = str(row["project_name"] or "").strip()
        if not pid and not name:
            continue
        # honour an explicit 父子项目 override stored in raw_json; else derive.
        parent_override = None
        raw = row["raw_json"]
        if raw:
            try:
                data = json.loads(raw)
                if isinstance(data, dict) and "parent_id" in data:
                    parent_override = data.get("parent_id")
            except (ValueError, TypeError):
                pass
        projects.append(make_project(pid, name, parent_override, project_number=project_number,
            participates_in_cost=participates_in_cost_summary(row["show_in_cost_summary"],row["cost_owner"])))
    return ProjectIndex(projects)


@dataclass(frozen=True)
class MasterImportResult:
    projects_upserted: int = 0   # = projects_added + projects_updated (兼容旧字段)
    projects_deleted: int = 0
    vendors_upserted: int = 0    # = vendors_added + vendors_updated (兼容旧字段)
    vendors_deleted: int = 0
    # ★大改造III A1(第11项): 区分"新增"(库里原本没有的 id)与"更新"(已存在的 id)。
    # 重导同一文件 → added=0、updated=全部, 不再把全部行误报为"新增"。
    projects_added: int = 0
    projects_updated: int = 0
    vendors_added: int = 0
    vendors_updated: int = 0


@dataclass(frozen=True)
class MasterImportPreview:
    """硬化 A3 导入前预览: 这次导入会「改动」多少已有数据(可能覆盖别人的修改)。

    与 ``MasterImportResult`` 不同, 这里只数**内容真的会变**的行(改名 / replace 软删),
    新增不算「覆盖风险」。``changed_*`` 是抽样给用户看的 (id, 旧值→新值)。"""

    projects_added: int = 0
    projects_changed: int = 0
    projects_deleted: int = 0
    vendors_added: int = 0
    vendors_changed: int = 0
    vendors_deleted: int = 0
    changed_samples: tuple = ()  # ((kind, id, old, new), ...) 给确认弹窗展示

    @property
    def overwrites(self) -> int:
        """会覆盖已有内容的行数(改动 + 软删)—— >0 才需要弹确认。"""
        return (
            self.projects_changed
            + self.projects_deleted
            + self.vendors_changed
            + self.vendors_deleted
        )


def preview_master_import(
    dao, org_id: str, project_index, vendor_index, *, mode: str = "merge"
) -> MasterImportPreview:
    """不写库, 只算这次导入相对**当前本地镜像**(调用方应先 pull 到最新云端)会改动哪些已有行。

    与 ``import_master_indexes`` 同样跳过 ``source='manual'`` 的手动行(导入永不动它们)。
    用于导入前给用户一个「会覆盖 N 行已有数据」的确认。"""

    def _is_manual(row) -> bool:
        try:
            return (row["source"] or "") == "manual"
        except (KeyError, IndexError, TypeError):
            return False

    samples: list = []

    def _scan(existing_rows, incoming, id_attr, name_attr, id_col, name_col, kind):
        manual = {str(r[id_col]).strip() for r in existing_rows if _is_manual(r)}
        cur = {
            str(r[id_col]).strip(): str(r[name_col] or "").strip()
            for r in existing_rows
            if not _is_manual(r)
        }
        incoming_ids = set()
        added = changed = 0
        for it in getattr(incoming, "all", []):
            iid = str(getattr(it, id_attr)).strip()
            iname = str(getattr(it, name_attr) or "").strip()
            incoming_ids.add(iid)
            if iid in manual:
                continue
            if iid not in cur:
                added += 1
            elif cur[iid] != iname:
                changed += 1
                if len(samples) < 50:
                    samples.append((kind, iid, cur[iid], iname))
        deleted = 0
        if mode == "replace":
            for rid, _name in cur.items():
                if rid not in incoming_ids:
                    deleted += 1
        return added, changed, deleted

    existing_projects = list(dao.list_projects(org_id, include_deleted=True))
    projects_by_name = _unique_projects_by_name(existing_projects)
    incoming_projects = _validated_incoming_projects(project_index)
    incoming_names = {key for key, _project in incoming_projects}
    p_add = p_chg = 0
    for key, project in incoming_projects:
        existing = projects_by_name.get(key)
        if existing is None:
            p_add += 1
            continue
        if _is_manual(existing):
            continue
        old_name = str(existing["project_name"] or "").strip()
        old_number = str(existing["project_number"] or "").strip()
        new_name = str(getattr(project, "name", "") or "").strip()
        new_number = (
            str(getattr(project, "project_number", "") or "").strip()
            or old_number
        )
        if old_name != new_name or old_number != new_number:
            p_chg += 1
            if len(samples) < 50:
                samples.append(
                    (
                        "项目",
                        str(existing["project_id"]),
                        f"{old_number} {old_name}".strip(),
                        f"{new_number} {new_name}".strip(),
                    )
                )
    p_del = 0
    if mode == "replace":
        for row in existing_projects:
            if int(row["is_deleted"] or 0) != 0:
                continue
            if _is_manual(row):
                continue
            if _normalized_project_name(row["project_name"]) not in incoming_names:
                p_del += 1
    v_add, v_chg, v_del = _scan(
        list(dao.list_vendors(org_id)),
        vendor_index,
        "vendor_id",
        "name",
        "vendor_id",
        "vendor_name",
        "供应商",
    )
    return MasterImportPreview(
        projects_added=p_add,
        projects_changed=p_chg,
        projects_deleted=p_del,
        vendors_added=v_add,
        vendors_changed=v_chg,
        vendors_deleted=v_del,
        changed_samples=tuple(samples),
    )


def import_master_indexes(
    dao,
    org_id: str,
    project_index,
    vendor_index,
    *,
    mode: str = "merge",
) -> MasterImportResult:
    """Bulk-import an xlsx-loaded Project/Vendor index into the DB master tables.

    ``mode="merge"`` upserts every incoming row (add new / update existing by id),
    leaving in-app rows not in the file untouched. ``mode="replace"`` additionally
    soft-deletes any existing id that the file does NOT contain (file becomes the
    source of truth). Reuses the audited DAO writes (revision++ / updated_at /
    soft-delete) so an import behaves like a batch of manual edits.

    ⑤ 完全保护(owner 确认): 来源=``manual`` 的行(用户在管理界面手动新增/修改)既不被
    导入覆盖、也不被 replace 软删。旧库里没有 source 标记的行(NULL) 视为 import,照常
    更新/软删。"""

    def _is_manual(row) -> bool:
        try:
            return (row["source"] or "") == "manual"
        except (KeyError, IndexError, TypeError):
            return False

    existing_p = list(dao.list_projects(org_id, include_deleted=True))
    projects_by_name = _unique_projects_by_name(existing_p)
    validated_projects = _validated_incoming_projects(project_index)
    p_added = 0
    p_updated = 0
    incoming_p: set[str] = set()
    for name_key, p in validated_projects:
        existing = projects_by_name.get(name_key)
        pid = str(existing["project_id"]).strip() if existing is not None else ""
        if not pid:
            pid = f"project-{uuid.uuid4().hex}"
        incoming_p.add(pid)
        if existing is not None and _is_manual(existing):
            if int(existing["is_deleted"] or 0) == 0:
                continue  # 活跃手动行 → 不覆盖
            raise ValueError("project_name_manual_deleted_requires_restore")
        if existing is not None:
            p_updated += 1
        else:
            p_added += 1
        dao.upsert_project(
            org_id,
            pid,
            p.name,
            project_number=(
                str(getattr(p, "project_number", "") or "").strip()
                or (
                    str(existing["project_number"] or "").strip()
                    if existing is not None
                    else ""
                )
            ),
            source="import",
        )
    p_up = p_added + p_updated
    p_del = 0
    if mode == "replace":
        for row in existing_p:
            pid = str(row["project_id"]).strip()
            if int(row["is_deleted"] or 0) != 0 or pid in incoming_p or _is_manual(row):
                continue  # 文件里有 或 手动行 → 不软删
            dao.soft_delete_project(org_id, row["project_id"])
            p_del += 1

    existing_v = list(dao.list_vendors(org_id))
    manual_v = {str(r["vendor_id"]).strip() for r in existing_v if _is_manual(r)}
    known_v = {str(r["vendor_id"]).strip() for r in existing_v}  # 库里已存在的 id → 判新增/更新
    v_added = 0
    v_updated = 0
    incoming_v = set()
    for v in getattr(vendor_index, "all", []):
        vid = str(v.vendor_id).strip()
        incoming_v.add(vid)
        if vid in manual_v:
            continue  # 手动行 → 不覆盖
        if vid in known_v:
            v_updated += 1
        else:
            v_added += 1
            known_v.add(vid)  # 同一文件内重复 id, 后续算更新, 不重复计新增
        dao.upsert_vendor(
            org_id,
            v.vendor_id,
            v.name,
            vendor_number=getattr(v, "vendor_number", None),
            source="import",
        )
    v_up = v_added + v_updated
    v_del = 0
    if mode == "replace":
        for row in existing_v:
            vid = str(row["vendor_id"]).strip()
            if vid in incoming_v or _is_manual(row):
                continue  # 文件里有 或 手动行 → 不软删
            dao.soft_delete_vendor(org_id, row["vendor_id"])
            v_del += 1
    return MasterImportResult(
        projects_upserted=p_up,
        projects_deleted=p_del,
        vendors_upserted=v_up,
        vendors_deleted=v_del,
        projects_added=p_added,
        projects_updated=p_updated,
        vendors_added=v_added,
        vendors_updated=v_updated,
    )


def recognize_vendors_if_missing(db, vendor_index, *, batch_size: int = 2000, should_abort=None) -> int:
    """One-time per-flow 收款单位(vendor) recognition for flows that have none yet
    (item 1C-2 识别供应商名称). FROZEN: only fills rows whose recognised vendor state
    is empty, so it runs once then is a cheap no-op (guarded by a COUNT). Vendor is
    per-flow (payee) → the same on every split row of that flow. Returns the number
    of flows newly recognised."""
    if db is None or vendor_index is None:
        return 0
    from costflow.recovery.runtime_mode import local_flow_recovery_explicitly_enabled

    if not local_flow_recovery_explicitly_enabled(db):
        return 0
    from costflow.recovery.legacy_master_flow_runtime import (
        recognize_vendors_if_missing as recognize_legacy_vendors,
    )

    return recognize_legacy_vendors(
        db,
        vendor_index,
        batch_size=batch_size,
        should_abort=should_abort,
    )


def rerecognize_unmatched_vendors(records, vendor_resolver, *, valid_vendor_ids=None) -> list:
    """第二批 ④ + ① 动态识别(供应商侧): 重新识别"没认出来"或"指向已删供应商"的流程。

    重识别范围:
    - Case A (原 ④): ``recognized_vendor_id`` 为空(=未匹配) 且 state≠"user"
    - Case B (新 ①): ``recognized_vendor_id`` 已设, 但该 ID 不在 valid_vendor_ids 中
      (供应商被删除 → 孤儿 ID, 行仍显示旧供应商名)
    state=user 的行一律冻结。

    valid_vendor_ids: 当前活跃供应商 ID 集合(None=不检查孤儿, 向后兼容)。

    Case B 结果:
    - 能匹配到新供应商 → 更新
    - 匹配不到 → 清空 vendor_id, state=unmatched (不再显示已删供应商旧名称)
    """
    changed: list = []
    if vendor_resolver is None:
        return changed
    for rec in records or []:
        derived = getattr(rec, "derived", None) or {}
        if str(derived.get("recognized_vendor_state") or "") == "user":
            continue  # 人工确认 → 冻结
        vid = str(derived.get("recognized_vendor_id") or "").strip()
        if vid:
            # 有 ID: 检查是否孤儿(仅当传入了 valid_vendor_ids)
            if valid_vendor_ids is None or vid in valid_vendor_ids:
                continue  # 有效 ID 或不检查孤儿 → 冻结
            # Case B: 孤儿 ID → 往下走重识别
        # Case A (vid 空) 或 Case B (vid 孤儿) → 尝试重识别
        payee = str((rec.get("payee") if hasattr(rec, "get") else "") or "").strip()
        if not payee:
            continue
        try:
            res = vendor_resolver.resolve(payee)
        except Exception as e:  # pragma: no cover - defensive
            print(f"rerecognize_unmatched_vendors resolve warning: {e}")
            continue
        d = getattr(rec, "derived", None)
        if d is None:
            d = {}
            rec.derived = d
        if not getattr(res, "vendor_id", ""):
            # 匹配不到:
            # Case A: 还是认不出 → 原样不动(不产生无谓写入)
            # Case B: 孤儿, 清空旧 ID, 标 unmatched(不再显示已删供应商名称)
            if vid:
                d["recognized_vendor_id"] = ""
                d["recognized_vendor_name"] = ""
                d["recognized_vendor_state"] = "unmatched"
                changed.append(rec)
            continue
        d["recognized_vendor_id"] = res.vendor_id
        d["recognized_vendor_name"] = res.vendor_name
        d["recognized_vendor_state"] = res.state
        changed.append(rec)
    return changed


# owner 2026-06-07: 主数据「为空时」从 inputs/ 下的默认主数据 Excel 一次性播种
# (Project/Vendor 工作表 → 项目信息/供应商视角的初始项目名/供应商名)。只在 DB 为空时播种,
# 已有数据则以 DB 为准、不覆盖(用户在视角里的编辑生效)。文件放 inputs/(.gitignore: 不入库)。
MASTER_DATA_SEED_FILES = (
    "master_data_seed.xlsx",
    "Master Data in Speed Sage.xlsx",
    "Master Data.xlsx",
)


def _find_master_seed_file(idir: str) -> str:
    if not idir:
        return ""
    for name in MASTER_DATA_SEED_FILES:
        path = os.path.join(idir, name)
        if os.path.isfile(path):
            return path
    return ""


def seed_master_data_if_empty(db, idir: str, org_id: str = LOCAL_ORG_ID) -> bool:
    """DB 主数据为空时, 从 inputs/ 的默认主数据 Excel 播种 Project/Vendor。返回是否播种。

    只在 ``cloud_project_master`` 与 ``cloud_vendor_master`` 都为空时触发(避免覆盖用户编辑);
    导入走与「从 Excel 导入」相同的 :func:`import_master_indexes`(merge, source='import')。"""
    if db is None:
        return False
    try:
        dao = MasterDataMirrorDAO(db)
        if dao.project_count(org_id) > 0 or dao.vendor_count(org_id) > 0:
            return False  # 已有主数据 → DB 为准, 不再播种
    except Exception as e:  # pragma: no cover - defensive
        print(f"seed_master_data_if_empty count warning: {e}")
        return False
    seed_path = _find_master_seed_file(idir)
    if not seed_path:
        return False
    try:
        from costflow.project_map import load_projects, load_vendors

        projects = load_projects(seed_path, "")
        vendors = load_vendors(seed_path, "")
        if not projects.all and not vendors.all:
            return False
        import_master_indexes(dao, org_id, projects, vendors, mode="merge")
        print(
            f"主数据默认播种: 从 {os.path.basename(seed_path)} 导入 "
            f"项目 {len(projects.all)} / 供应商 {len(vendors.all)}。"
        )
        return True
    except Exception as e:  # pragma: no cover - defensive
        print(f"seed_master_data_if_empty warning: {e}")
        return False


def resolve_master_indexes(db, lookup_path: str, idir: str, org_id: str = LOCAL_ORG_ID):
    """Return ``(ProjectIndex, VendorIndex)`` from the DB.

    主数据以 **DB 为准**; 仅在 DB 为空时从 ``inputs/`` 的默认主数据 Excel 一次性播种
    (:func:`seed_master_data_if_empty`, owner 2026-06-07)。已有数据不再用 xlsx 覆盖,
    用户在项目信息/供应商视角的编辑生效。「从 Excel 导入」按钮是另一条随时可用的入口。"""
    if db is not None:
        try:
            seed_master_data_if_empty(db, idir, org_id)
            dao = MasterDataMirrorDAO(db)
            if dao.project_count(org_id) > 0 or dao.vendor_count(org_id) > 0:
                return load_projects_from_db(db, org_id), load_vendors_from_db(db, org_id)
        except Exception as e:  # pragma: no cover - defensive
            print(f"resolve_master_indexes db read warning: {e}")
    return ProjectIndex([]), VendorIndex([])


def load_vendors_from_db(db: Database, org_id: str = LOCAL_ORG_ID) -> VendorIndex:
    """Build a ``VendorIndex`` from the local ``cloud_vendor_master`` table
    (DB is the source of truth; see :func:`load_projects_from_db`)."""
    rows = db.fetchall(
        "SELECT vendor_id, vendor_number, vendor_name FROM cloud_vendor_master "
        "WHERE org_id=? AND COALESCE(is_deleted, 0)=0 "
        "ORDER BY COALESCE(vendor_number, vendor_id), vendor_name",
        (org_id,),
    )
    vendors = []
    seen = set()
    for row in rows:
        vid = str(row["vendor_id"] or "").strip()
        vendor_number = str(row["vendor_number"] if row["vendor_number"] is not None else vid)
        vendor_number = vendor_number.strip()
        name = str(row["vendor_name"] or "").strip()
        if not vid and not name:
            continue
        key = (vid.casefold(), name.casefold())
        if key in seen:
            continue
        seen.add(key)
        vendors.append(make_vendor(vid, name, vendor_number=vendor_number))
    return VendorIndex(vendors)


@dataclass(frozen=True)
class MasterDataSyncResult:
    project_count: int = 0
    vendor_count: int = 0


@dataclass(frozen=True)
class FlowRecognitionResult:
    record_key: str
    project: ProjectResolution
    vendor: VendorResolution


def sync_master_indexes_to_local(
    db: Database,
    project_index: ProjectIndex,
    vendor_index: VendorIndex,
    *,
    org_id: str = LOCAL_ORG_ID,
    source_file_hash: str = "",
    import_batch_id: str = "",
) -> MasterDataSyncResult:
    """Mirror already-loaded Project/Vendor master indexes into local SQLite."""
    dao = MasterDataMirrorDAO(db)
    project_count = dao.replace_projects(
        org_id,
        project_index.all,
        source_file_hash=source_file_hash,
        import_batch_id=import_batch_id,
    )
    vendor_count = dao.replace_vendors(
        org_id,
        vendor_index.all,
        source_file_hash=source_file_hash,
    )
    return MasterDataSyncResult(project_count=project_count, vendor_count=vendor_count)


class FlowRecognitionService:
    """Recognize Project/Vendor for flow rows and persist cache columns."""

    def __init__(self, project_resolver: ProjectResolver, vendor_resolver: VendorResolver):
        self.project_resolver = project_resolver
        self.vendor_resolver = vendor_resolver

    @classmethod
    def from_indexes(
        cls,
        project_index: ProjectIndex,
        vendor_index: VendorIndex,
        *,
        project_aliases: Optional[Dict[str, str]] = None,
        project_ignores: Optional[Iterable[str]] = None,
        vendor_aliases: Optional[Dict[str, str]] = None,
    ) -> "FlowRecognitionService":
        return cls(
            ProjectResolver(project_index, aliases=project_aliases, ignores=project_ignores),
            VendorResolver(vendor_index, aliases=vendor_aliases),
        )

    def recognize_row(self, row_or_record: Mapping[str, object] | Record) -> FlowRecognitionResult:
        row = _row_values(row_or_record)
        record_key = _clean(row.get("record_key"))
        project = self.recognize_project(row)
        vendor = self.recognize_vendor(row)
        return FlowRecognitionResult(record_key=record_key, project=project, vendor=vendor)

    def recognize_project(self, row: Mapping[str, object]) -> ProjectResolution:
        tokens = _project_tokens(row)
        if not tokens:
            return ProjectResolution(raw_token="", state="unmatched", method="none", score=0.0)
        resolutions: List[ProjectResolution] = []
        for token in tokens:
            resolutions.extend(self.project_resolver.resolve_text(token) or [])
        if not resolutions:
            return ProjectResolution(raw_token=" | ".join(tokens), state="unmatched", method="none")
        if any(res.state == "ambiguous" for res in resolutions):
            candidates = []
            for res in resolutions:
                candidates.extend(res.candidates)
            return ProjectResolution(
                raw_token=" | ".join(tokens),
                state="ambiguous",
                method="ambiguous",
                score=max((res.score for res in resolutions), default=0.0),
                candidates=candidates,
            )
        matched = [res for res in resolutions if res.project_id]
        unmatched = [res for res in resolutions if not res.project_id]
        if not matched:
            return ProjectResolution(
                raw_token=" | ".join(tokens),
                state="unmatched",
                method=resolutions[0].method or "none",
                score=max((res.score for res in resolutions), default=0.0),
            )
        project_ids = {res.project_id for res in matched}
        if len(project_ids) > 1:
            return ProjectResolution(
                raw_token=" | ".join(tokens),
                state="ambiguous",
                method="multi_project",
                score=max(res.score for res in matched),
            )
        best = max(matched, key=lambda res: res.score)
        state = best.state
        method = best.method
        score = best.score
        if unmatched:
            state = "suggested"
            method = f"{method}+partial" if method else "partial"
            score = min(score, 0.75)
        return ProjectResolution(
            raw_token=best.raw_token,
            project_id=best.project_id,
            project_name=best.project_name,
            state=state,
            method=method,
            score=score,
        )

    def recognize_vendor(self, row: Mapping[str, object]) -> VendorResolution:
        raw_name = _first_text(row, ("raw_vendor_name", "payee", "flow_payee", "vendor_name"))
        if not raw_name:
            return VendorResolution(raw_name="", state="unmatched", method="none", score=0.0)
        return self.vendor_resolver.resolve(raw_name)

    def recognize_flow_transactions(self, db: Database) -> List[FlowRecognitionResult]:
        from costflow.recovery.runtime_mode import local_flow_recovery_explicitly_enabled

        if not local_flow_recovery_explicitly_enabled(db):
            return []
        from costflow.recovery.legacy_master_flow_runtime import (
            recognize_flow_transactions,
        )

        return recognize_flow_transactions(self, db)

    def recognize_and_persist_all(
        self,
        db: Database,
        *,
        progress=None,
        should_abort=None,
        batch_size: int = 2000,
    ) -> Dict[str, int]:
        """Recognize every flow row and persist the result, batching the writes.

        Designed for a background worker: recognition itself is in-memory
        (~1.3ms/row); the 2-UPDATEs-per-row persist is wrapped in transactions
        of ``batch_size`` so it doesn't issue 50k+ auto-commits. ``progress(done,
        total)`` is called periodically and ``should_abort()`` lets the caller
        cancel between rows. Returns counts keyed by recognition state.
        """
        from costflow.recovery.runtime_mode import local_flow_recovery_explicitly_enabled

        if not local_flow_recovery_explicitly_enabled(db):
            return {}
        from costflow.recovery.legacy_master_flow_runtime import recognize_and_persist_all

        return recognize_and_persist_all(
            self,
            db,
            progress=progress,
            should_abort=should_abort,
            batch_size=batch_size,
        )


def _row_values(row_or_record: Mapping[str, object] | Record) -> Dict[str, object]:
    if isinstance(row_or_record, Record):
        data: Dict[str, object] = dict(row_or_record.effective)
        data["record_key"] = row_or_record.record_key
        return data
    return dict(row_or_record)


def _project_tokens(row: Mapping[str, object]) -> List[str]:
    values = [
        _clean(row.get("source_project_token")),
        _clean(row.get("source_project_text")),
        _clean(row.get("sw_project_addr")),
        _clean(row.get("desc_project_addr")),
        _clean(row.get("desc_project")),
    ]
    seen: set[str] = set()
    out: List[str] = []
    for value in values:
        if not value:
            continue
        key = value.casefold()
        if key in seen:
            continue
        seen.add(key)
        out.append(value)
    return out


def _first_text(row: Mapping[str, object], keys: Iterable[str]) -> str:
    for key in keys:
        value = _clean(row.get(key))
        if value:
            return value
    return ""


def _clean(value: object) -> str:
    from costflow.project_map import _name_text

    return _name_text(value)

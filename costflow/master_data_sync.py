"""Master-data mirror sync and flow recognition cache services.

Reuse the shared project and supplier recognition rules for local SQLite recovery.
"""

from __future__ import annotations

import json
import os
import uuid
from dataclasses import dataclass, replace
from typing import Dict, Iterable, List, Mapping, Optional

from .db import Database, MasterDataMirrorDAO
from .project_map import (
    ProjectIndex,
    ProjectResolution,
    ProjectResolver,
    VendorIndex,
    VendorResolution,
    VendorResolver,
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
    from .services.project_directory_authority import (
        project_from_master_row,
        project_source_alias_owners,
    )

    rows = [dict(row) for row in rows if row["project_id"] or row["project_name"]]
    return ProjectIndex([project_from_master_row(row) for row in rows], source_aliases=project_source_alias_owners(rows))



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
    """Refresh automatic supplier cache entries and return the changed row count."""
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
    """Recompute automatic identities from the source, even if the previous ID still exists."""
    from .services.supplier_identity import unlisted_supplier_captions

    if vendor_resolver is None:
        return []
    # The old no-directory call cannot establish that an absent ID was deleted.
    partial_index = valid_vendor_ids is None and type(vendor_resolver) is VendorResolver
    vendor_resolver = _directory_resolver(vendor_resolver)
    pending = []
    for rec in records or ():
        derived = getattr(rec, "derived", None) or {}
        if _protected_vendor(derived):
            continue
        vid = derived.get("recognized_vendor_id")
        if partial_index and vid and vid.upper() not in vendor_resolver.index.by_id:
            continue
        source = derived.get("original_source") or getattr(rec, "effective", None) or {"payee": rec.get("payee")}
        resolution = _recognize_vendor(source, vendor_resolver)
        if not resolution.vendor_name and not vid and not derived.get("recognized_vendor_name") and not rec.get("payee"):
            continue
        pending.append((rec, resolution))
    captions = unlisted_supplier_captions(v.vendor_name for _, v in pending if not v.vendor_id)
    changed = []
    for rec, resolution in pending:
        name = resolution.vendor_name if resolution.vendor_id else captions.get(resolution.vendor_name, resolution.vendor_name)
        updates = {"recognized_vendor_id": resolution.vendor_id, "recognized_vendor_name": name,
                   "recognized_vendor_state": resolution.state,
                   "recognized_vendor_method": resolution.method,
                   "recognized_vendor_score": resolution.score}
        derived = getattr(rec, "derived", None)
        if derived is None:
            rec.derived = derived = {}
        if any(derived.get(key) != value for key, value in updates.items()):
            derived.update(updates)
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
        "SELECT vendor_id, vendor_number, vendor_name, raw_json, source, scope_of_work FROM cloud_vendor_master "
        "WHERE org_id=? AND COALESCE(is_deleted, 0)=0 "
        "ORDER BY COALESCE(vendor_number, vendor_id), vendor_name",
        (org_id,),
    )
    supplier_rows = []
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
        try:
            payload = json.loads(row["raw_json"] or "{}")
        except (TypeError, ValueError):
            payload = {}
        if not isinstance(payload, dict):
            payload = {}
        aliases = payload.get("recognition_aliases", payload.get("source_payee_names"))
        supplier_rows.append({
            "vendor_id": vid, "vendor_number": vendor_number, "vendor_name": name,
            "is_supplemental": payload.get("is_supplemental", row["source"] == "auto_supplier" or vid.startswith("supplier-auto-")),
            "recognition_aliases": aliases if isinstance(aliases, list) else [],
            "scope_of_work": row["scope_of_work"] or payload.get("scope_of_work") or "",
        })
    index = VendorIndex(vendors)
    index.supplier_rows = supplier_rows
    return index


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
        supplier_rows=getattr(vendor_index, 'supplier_rows', ()),
        source_file_hash=source_file_hash,
    )
    return MasterDataSyncResult(project_count=project_count, vendor_count=vendor_count)


def _directory_resolver(resolver):
    from .services.supplier_directory import supplier_resolver_from_index

    if type(resolver) is VendorResolver:
        return supplier_resolver_from_index(resolver.index, aliases=resolver.aliases)
    return resolver


def _protected_vendor(row):
    return row.get("vendor_is_manual") or row.get("recognized_vendor_state") in ("user", "manual")


def _recognize_vendor(row, resolver):
    from .services.supplier_identity import observed_vendor_resolution

    if _protected_vendor(row):
        return VendorResolution(
            raw_name=_clean(row.get("payee")), vendor_id=_clean(row.get("recognized_vendor_id")),
            vendor_name=_clean(row.get("recognized_vendor_name")), state=row.get("recognized_vendor_state") or "user",
            method=_clean(row.get("recognized_vendor_method")), score=float(row.get("recognized_vendor_score") or 0),
        )
    payee = row["payee"] if "payee" in row else _first_text(row, ("raw_vendor_name", "flow_payee", "vendor_name"))
    result = observed_vendor_resolution({**row, "payee": payee}, resolver)
    return result if result.vendor_id else replace(result, method="original_name" if result.vendor_name else "invalid_payee")


class FlowRecognitionService:
    """Recognize Project/Vendor for flow rows and persist cache columns."""

    def __init__(self, project_resolver: ProjectResolver, vendor_resolver: VendorResolver):
        self.project_resolver = project_resolver
        self.vendor_resolver = _directory_resolver(vendor_resolver)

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
        from .services.supplier_directory import supplier_resolver_from_index

        return cls(
            ProjectResolver(project_index, aliases=project_aliases, ignores=project_ignores),
            supplier_resolver_from_index(vendor_index, aliases=vendor_aliases),
        )

    def recognize_row(self, row_or_record: Mapping[str, object] | Record) -> FlowRecognitionResult:
        row = _row_values(row_or_record)
        record_key = _clean(row.get("record_key"))
        project = self.recognize_project(row)
        source = row
        if isinstance(row_or_record, Record):
            derived = row_or_record.derived
            source = derived.get("original_source") or row
            if _protected_vendor(derived):
                source = {**source, **derived}
        vendor = self.recognize_vendor(source)
        return FlowRecognitionResult(record_key=record_key, project=project, vendor=vendor)

    def recognize_project(self, row: Mapping[str, object]) -> ProjectResolution:
        from dataclasses import replace

        from .services.source_flow_details import _item_project_evidence

        primary = _first_text(row, ("sw_project_addr", "source_project_text", "source_project_token"))
        entry = {"project": primary, "amount": row.get("amount"), "project_evidence": row}
        targets = {result.key: result for _, result in
                   _item_project_evidence(entry, row, self.project_resolver, single_item=True)}
        if len(targets) == 1:
            result = next(iter(targets.values()))
            if result.state == "ambiguous":
                return replace(result, method="ambiguous")
            if result.original_name and not result.project_id:
                return replace(result, project_name=result.original_name)
            return result
        if targets:
            return ProjectResolution(raw_token=primary, state="ambiguous", method="multi_project")
        hint = self.project_resolver.resolve_token(primary)
        if hint.state == "ambiguous":
            return replace(hint, method="ambiguous")
        if hint.state == "ignored":
            return hint
        return ProjectResolution(raw_token=primary, state="unmatched", method="none")

    def recognize_vendor(self, row: Mapping[str, object]) -> VendorResolution:
        return _recognize_vendor(row, self.vendor_resolver)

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


def _first_text(row: Mapping[str, object], keys: Iterable[str]) -> str:
    for key in keys:
        value = _clean(row.get(key))
        if value:
            return value
    return ""


def _clean(value: object) -> str:
    from costflow.project_map import _name_text

    return _name_text(value)

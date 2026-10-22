"""Project-scoped cost-code pending override persistence.

L1 and L2 pending values are independent sticky locks.  A write changes
only its target node; ancestor and descendant locks remain stored so the
shared calculator can propagate a child delta upward until it reaches a
manually locked parent.  Clearing a pending-cost cell stores an explicit zero
lock on that node; it never unlocks the formula.  Incurred is a formula output
and is never writable through this service.

Persistence uses ``CostCodeOverrideDAO`` with project + cost-code + field
identity.  The lazy per-project migration keeps the historical settings blob
readable while moving effective pending and pending-remark values into the
authoritative override table.
"""

from __future__ import annotations

import time
from decimal import Decimal, InvalidOperation
from typing import Dict, List, Optional

from ..cost_rollup import code_level
from ..db import (
    AuditLogDAO,
    CostCodeOverrideDAO,
    Database,
    SettingsDAO,
)

# 旧 JSON blob 里的列名 → 新表 field_key 的映射 (键随 owner 2026-06-24 改造前的 cc-{code} 内嵌格式)
_LEGACY_FIELD_MAP: Dict[str, str] = {
    "subject_unincurred_dynamic_cost": "unincurred",
    "subject_incurred_dynamic_cost": "incurred",
    "subject_unincurred_remark": "unincurred_remark",
}

#: settings 里标记某项目已完成 lazy 迁移的 key 前缀。每项目独立, 避免重复迁。
_MIGRATED_FLAG_PREFIX = "cost_code_override_migrated_"


def _effective_override_field(cost_code: str, field_key: str) -> bool:
    """Whether a historical row may participate in current calculations."""
    if field_key == "unincurred":
        return code_level(cost_code) in {1, 2}
    if field_key == "unincurred_remark":
        return True
    return False


def _validate_writable_override(cost_code: str, field_key: str) -> None:
    if field_key == "incurred":
        raise ValueError("incurred is a formula output and is not editable")
    if field_key == "unincurred" and code_level(cost_code) not in {1, 2}:
        raise ValueError(
            "pending cost is editable only on a standard L1/L2 cost-code row"
        )
    if field_key not in {"unincurred", "unincurred_remark"}:
        raise ValueError(f"unsupported cost-code override field: {field_key}")


def _blank_override_value(value: object) -> bool:
    """Whether UI input is blank and therefore means an explicit zero lock."""
    return value is None or (isinstance(value, str) and not value.strip())


def _normalize_pending_override_value(value: object) -> str:
    """Validate and canonicalize a non-blank pending amount like PostgreSQL."""
    text = str(value).replace(",", "").strip()
    try:
        amount = Decimal(text)
    except (InvalidOperation, ValueError) as exc:
        raise ValueError("pending cost override must be numeric") from exc
    if not amount.is_finite():
        raise ValueError("pending cost override must be finite")
    return format(amount, "f")


def _to_float(v) -> float:
    try:
        return float(str(v or "0").replace(",", "").strip() or 0.0)
    except (TypeError, ValueError):
        return 0.0


def _active_override_write_is_noop(
    current: dict | None,
    value: object,
    *,
    default_value_at_edit: object = None,
    reason: object = None,
) -> bool:
    """Whether an upsert would leave the active business value unchanged."""

    if not current or int(current.get("is_deleted", 0) or 0) != 0:
        return False
    if str(current.get("override_value") or "") != str(value if value is not None else ""):
        return False
    if default_value_at_edit is not None and str(
        current.get("default_value_at_edit") or ""
    ) != str(default_value_at_edit):
        return False
    return reason is None or str(current.get("reason") or "") == str(reason)


class CostCodeOverrideService:
    """Override service with target-only writes, sync, audit, and cache invalidation.

    构造时只需 ``Database`` 句柄; 同步入队 (``enqueue_sync``) 与审计记录 (``log_change``) 通过
    可选回调注入, 这样测试不依赖 Qt main_window 也能跑(回调留空时仅本地落库 + 缓存失效)。
    """

    def __init__(
        self,
        db: Database,
        *,
        org_id: str = "local",
        enqueue_sync=None,
        log_change=None,
        invalidate_cache=None,
    ):
        self.db = db
        self.org_id = org_id
        self.dao = CostCodeOverrideDAO(db)
        self._enqueue_sync = enqueue_sync
        self._log_change = log_change
        self._invalidate_cache = invalidate_cache
        self._audit_dao = AuditLogDAO(db)

    # ------------------------------------------------------------------ read
    def snapshot_overrides_for_project(
        self,
        project_id: str,
        *,
        legacy_analysis_overrides: Optional[Dict[str, Dict[str, str]]] = None,
    ) -> Dict[str, Dict[str, str]]:
        """返回该项目所有覆盖, 形为 ``{cc-{code}: {col_key: value}}`` (与旧 analysis_overrides 同形)。

        Presenter 直接当 analysis_overrides 用, 零改造接入。lazy 迁移触发条件:
          * 该项目未在 settings 里打迁移标记
          * legacy_analysis_overrides 非空 (旧 JSON blob 里有数据)
        触发后: 把旧 blob 里 cc-{code}: {col: val} 全部按本 project_id 写进新表, 并打迁移标记。
        因为旧 blob 不带 project_id, 我们假设它属于当前项目 (owner 已同意此 lazy 策略, 错的回头
        在 UI 上重清/重改即可)。已打过标记的项目跳过, 避免重复迁。
        """
        self._lazy_migrate(project_id, legacy_analysis_overrides)
        by_code = self.dao.by_code(self.org_id, project_id)
        # 反向把 field_key → 旧列名, 拼成 cc-{code}: {col_key: value} 形 (旧 presenter 直读)
        out: Dict[str, Dict[str, str]] = {}
        reverse_map = {v: k for k, v in _LEGACY_FIELD_MAP.items()}
        for code, fields in by_code.items():
            row: Dict[str, str] = {}
            for fk, val in fields.items():
                if not _effective_override_field(code, fk):
                    continue
                col = reverse_map.get(fk, fk)
                row[col] = val
            if row:
                out[f"cc-{code}"] = row
        return out

    def get(self, project_id: str, cost_code: str, field_key: str) -> Optional[str]:
        if not _effective_override_field(cost_code, field_key):
            return None
        rec = self.dao.get(self.org_id, project_id, cost_code, field_key)
        if not rec or int(rec.get("is_deleted", 0) or 0):
            return None
        return rec.get("override_value")

    # ------------------------------------------------------------------ write
    def set_leaf(
        self,
        project_id: str,
        cost_code: str,
        field_key: str,
        value,
        *,
        user_id: Optional[str] = None,
        default_value_at_edit=None,
        reason: Optional[str] = None,
    ) -> List[str]:
        """Write one pending lock without deleting any ancestor lock."""
        _validate_writable_override(cost_code, field_key)
        if field_key == "unincurred":
            if _blank_override_value(value):
                value = "0"
            value = _normalize_pending_override_value(value)
        current = self.dao.get(self.org_id, project_id, cost_code, field_key)
        if _active_override_write_is_noop(
            current,
            value,
            default_value_at_edit=default_value_at_edit,
            reason=reason,
        ):
            return []
        self.dao.upsert(
            self.org_id,
            project_id,
            cost_code,
            field_key,
            override_value=value,
            default_value_at_edit=default_value_at_edit,
            reason=reason,
        )
        self._post_write(
            project_id,
            cost_code,
            field_key,
            value,
            user_id=user_id,
            old_value=default_value_at_edit,
            extra_cleared=[],
            kind="set_leaf",
        )
        return []

    def set_parent(
        self,
        project_id: str,
        cost_code: str,
        field_key: str,
        value,
        *,
        all_descendants: List[str],
        user_id: Optional[str] = None,
        default_value_at_edit=None,
        reason: Optional[str] = None,
    ) -> List[str]:
        """Write one pending lock without deleting descendant or ancestor locks.

        ``all_descendants`` is retained in the API for compatibility with
        existing callers.  Upward propagation is a calculation concern; the
        store must retain every manually locked node so a child edit cannot
        overwrite a locked parent and a parent edit never writes downward.
        """
        del all_descendants
        _validate_writable_override(cost_code, field_key)
        if field_key == "unincurred":
            if _blank_override_value(value):
                value = "0"
            value = _normalize_pending_override_value(value)
        current = self.dao.get(self.org_id, project_id, cost_code, field_key)
        if _active_override_write_is_noop(
            current,
            value,
            default_value_at_edit=default_value_at_edit,
            reason=reason,
        ):
            return []
        self.dao.upsert(
            self.org_id,
            project_id,
            cost_code,
            field_key,
            override_value=value,
            default_value_at_edit=default_value_at_edit,
            reason=reason,
        )
        self._post_write(
            project_id,
            cost_code,
            field_key,
            value,
            user_id=user_id,
            old_value=default_value_at_edit,
            extra_cleared=[],
            kind="set_parent",
        )
        return []

    def clear(
        self,
        project_id: str,
        cost_code: str,
        field_key: str,
        *,
        user_id: Optional[str] = None,
    ) -> bool:
        """Apply the field's user-visible clear semantics to one node.

        Pending-cost clear is an explicit active numeric-zero lock.  Remarks
        retain the generic soft-delete behavior.  Neither path mutates any
        ancestor or descendant node.
        """
        _validate_writable_override(cost_code, field_key)
        if field_key == "unincurred":
            previous = self.dao.get(self.org_id, project_id, cost_code, field_key)
            already_zero = bool(
                previous
                and int(previous.get("is_deleted", 0) or 0) == 0
                and str(previous.get("override_value") or "").strip() == "0"
            )
            if already_zero:
                return False
            self.dao.upsert(
                self.org_id,
                project_id,
                cost_code,
                field_key,
                override_value="0",
                reason="user-cleared-to-zero",
            )
            self._post_write(
                project_id,
                cost_code,
                field_key,
                "0",
                user_id=user_id,
                old_value=(previous or {}).get("override_value"),
                extra_cleared=[],
                kind="set_zero",
            )
            return True
        was_present = self.dao.soft_delete(self.org_id, project_id, cost_code, field_key)
        if was_present:
            self._post_write(
                project_id,
                cost_code,
                field_key,
                "",
                user_id=user_id,
                old_value=None,
                extra_cleared=[],
                kind="clear",
            )
        return was_present

    # ------------------------------------------------------------------ undo 支持
    def export_project(self, project_id: str) -> List[Dict]:
        """Snapshot all project overrides for ``SnapshotOverrideEditCommand``."""
        return list(self.dao.list_for_project(self.org_id, project_id, include_deleted=True))

    def restore_project(self, project_id: str, snapshot: List[Dict]) -> None:
        """把 ``export_project`` 的快照原样写回(撤销用):
          * 快照里活跃的 → upsert 回原值(重新激活);
          * 快照里软删 / 快照里根本没有(=这次编辑后新建的) 且当前仍活跃 → 软删。
        每条真正改动同样入队同步 + 失效成本缓存, 跨机收敛与正常写入一致。"""
        snap_by_key: Dict[tuple, Dict] = {}
        for row in snapshot or []:
            snap_by_key[(str(row.get("cost_code", "")), str(row.get("field_key", "")))] = row
        cur_by_key: Dict[tuple, Dict] = {}
        for row in self.dao.list_for_project(self.org_id, project_id, include_deleted=True):
            cur_by_key[(str(row.get("cost_code", "")), str(row.get("field_key", "")))] = row
        touched: List[tuple] = []
        for key in set(snap_by_key) | set(cur_by_key):
            code, fk = key
            snap = snap_by_key.get(key)
            cur = cur_by_key.get(key)
            if snap is not None and int(snap.get("is_deleted", 0) or 0) == 0:
                cur_active = cur is not None and int(cur.get("is_deleted", 0) or 0) == 0
                if not cur_active or str(cur.get("override_value")) != str(snap.get("override_value")):
                    self.dao.upsert(
                        self.org_id,
                        project_id,
                        code,
                        fk,
                        override_value=snap.get("override_value"),
                        default_value_at_edit=snap.get("default_value_at_edit"),
                        reason="undo-restore",
                    )
                    touched.append(key)
            else:
                if cur is not None and int(cur.get("is_deleted", 0) or 0) == 0:
                    self.dao.soft_delete(self.org_id, project_id, code, fk)
                    touched.append(key)
        for code, fk in touched:
            if self._enqueue_sync is not None:
                try:
                    self._enqueue_sync(
                        "cost_code_override",
                        f"{project_id}:{code}:{fk}",
                        {
                            "org_id": self.org_id,
                            "project_id": project_id,
                            "cost_code": code,
                            "field_key": fk,
                        },
                    )
                except Exception as e:  # pragma: no cover - defensive
                    print(f"cost_code_override undo enqueue warning: {e}")
        if touched:
            if self._invalidate_cache is not None:
                try:
                    self._invalidate_cache("cost_summary")
                    self._invalidate_cache("cost_code")
                except Exception as e:  # pragma: no cover - defensive
                    print(f"cost_code_override undo invalidate warning: {e}")
            try:
                self._audit_dao.append(
                    entity_type="cost_code_override",
                    entity_key=f"{project_id}:__undo_restore__",
                    action="modify",
                    new_value=str(len(touched)),
                    project_id=project_id,
                    payload={"kind": "undo_restore", "restored_codes": [c for c, _ in touched]},
                )
            except Exception as e:  # pragma: no cover - defensive
                print(f"cost_code_override undo audit warning: {e}")

    # ------------------------------------------------------------------ post-write
    def _post_write(
        self,
        project_id: str,
        cost_code: str,
        field_key: str,
        value,
        *,
        user_id: Optional[str],
        old_value,
        extra_cleared: List[str],
        kind: str,
    ) -> None:
        # 1) 同步入队 (每个写入的码各排一条; cleared 旁路的码也排上, 让别机 LWW 收敛到软删)。
        if self._enqueue_sync is not None:
            payload = {
                "org_id": self.org_id,
                "project_id": project_id,
                "cost_code": cost_code,
                "field_key": field_key,
            }
            try:
                self._enqueue_sync("cost_code_override", f"{project_id}:{cost_code}:{field_key}", payload)
            except Exception as e:  # pragma: no cover - defensive
                print(f"cost_code_override enqueue warning: {e}")
            for cleared_code in extra_cleared:
                cleared_payload = {
                    "org_id": self.org_id,
                    "project_id": project_id,
                    "cost_code": cleared_code,
                    "field_key": field_key,
                }
                try:
                    self._enqueue_sync(
                        "cost_code_override",
                        f"{project_id}:{cleared_code}:{field_key}",
                        cleared_payload,
                    )
                except Exception as e:  # pragma: no cover - defensive
                    print(f"cost_code_override cascade enqueue warning: {e}")

        # 2) 审计落账 (走 AuditLogDAO 同其它主数据改动, 进「修改记录」)。
        try:
            self._audit_dao.append(
                entity_type="cost_code_override",
                entity_key=f"{project_id}:{cost_code}:{field_key}",
                action="modify" if kind != "clear" else "delete",
                field_key=field_key,
                old_value="" if old_value in (None, "") else str(old_value),
                new_value="" if value is None else str(value),
                created_by=user_id or "",
                project_id=project_id,
                payload={
                    "kind": kind,
                    "cost_code": cost_code,
                    "cascaded_codes": list(extra_cleared or []),
                },
            )
        except Exception as e:  # pragma: no cover - defensive
            print(f"cost_code_override audit warning: {e}")

        # 3) 失效成本相关缓存 (科目/费用类别/付款/成本汇总四视角共享)。
        if self._invalidate_cache is not None:
            try:
                self._invalidate_cache("cost_summary")
                self._invalidate_cache("cost_code")
            except Exception as e:  # pragma: no cover - defensive
                print(f"cost_code_override invalidate warning: {e}")

    # ------------------------------------------------------------------ lazy migrate
    def _lazy_migrate(
        self,
        project_id: str,
        legacy_analysis_overrides: Optional[Dict[str, Dict[str, str]]],
    ) -> None:
        if not legacy_analysis_overrides:
            return
        flag_key = f"{_MIGRATED_FLAG_PREFIX}{project_id}"
        settings = SettingsDAO(self.db)
        try:
            if settings.get(flag_key):
                return
        except Exception:
            return
        migrated = 0
        for row_id, fields in legacy_analysis_overrides.items():
            if not isinstance(fields, dict):
                continue
            code = str(row_id or "")
            if code.startswith("cc-"):
                code = code[3:]
            if not code:
                continue
            for col, val in fields.items():
                fk = _LEGACY_FIELD_MAP.get(str(col))
                if (
                    not fk
                    or val in (None, "")
                    # Preserve historical L3 locks during migration without
                    # exposing them as effective current calculation inputs.
                    or not (_effective_override_field(code, fk)
                            or (fk == "unincurred" and code_level(code) == 3))
                ):
                    continue
                try:
                    self.dao.upsert(
                        self.org_id,
                        project_id,
                        code,
                        fk,
                        override_value=val,
                        reason="legacy-migration:analysis_overrides",
                    )
                    migrated += 1
                except Exception as e:  # pragma: no cover - defensive
                    print(f"cost_code_override lazy migrate warning: {e}")
        try:
            settings.set(flag_key, str(time.time()))
        except Exception as e:  # pragma: no cover - defensive
            print(f"cost_code_override migrate flag warning: {e}")
        if migrated:
            try:
                self._audit_dao.append(
                    entity_type="cost_code_override",
                    entity_key=f"{project_id}:__migration__",
                    action="modify",
                    new_value=str(migrated),
                    project_id=project_id,
                    payload={
                        "kind": "lazy_migration",
                        "migrated_count": migrated,
                        "note": "settings.analysis_overrides 旧 JSON blob → cloud_cost_code_overrides "
                        "(按当前 project_id 归位; 旧 blob 不含 project_id 故 lazy 假设)",
                    },
                )
            except Exception as e:  # pragma: no cover - defensive
                print(f"cost_code_override migrate audit warning: {e}")

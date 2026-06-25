"""owner 2026-06-24 大改造: 科目码级覆盖三态切换服务。

# 大白话
科目视角的「待发生成本」单元格允许用户手改; 父级行也允许手改(整组 Excel 公式覆盖语义)。
本服务把三态切换的级联逻辑统一在一处:

  * **叶子手改** → 写叶子覆盖; 若该叶子的任一祖先(父级 / 一级)有同字段覆盖, 一并清掉
    (祖先覆盖作废, 父级重回 Σ 叶子求和)。
  * **父级手改** → 写父级覆盖; 该父级所有后代叶子的同字段覆盖**全部软删清空**(否则
    "叶子=3000/2000 但父级=1000" 会自相矛盾, owner 2026-06-24 明确)。
  * **清除手改** → 软删该格覆盖; 不动祖先/后代(其它格各自独立)。

# 与现有体系的关系
持久化走 ``CostCodeOverrideDAO`` (新表 cloud_cost_code_overrides, 主键 项目×科目码×字段),
替代旧的 settings.analysis_overrides JSON blob(按 cc-{code} 索引、**无 project_id 跨项目串错**)。
迁移采取 lazy per-project: 首次某项目调 ``snapshot_overrides_for_project`` 时, 若该项目尚未
迁移 + 旧 blob 里有按 cc-{code} 索引的旧条目 → 把它们一次性按该 project_id 写进新表 + 在 settings
表打个 ``cost_code_override_migrated_<project>`` 标记防重复迁移。整体目标: 旧表零硬删, 新表是
新写入唯一目的地; 显示层从新表读 + 旧 blob 当兜底(过渡期, M5 阶段彻底切干净)。

字段约定 (field_key):
  * ``unincurred`` —— 待发生成本 (M2 起的核心)
  * ``incurred``   —— 已发生成本 (科目视角原本就支持手改, 一并迁入)
  * ``unincurred_remark`` —— 待发生备注

cost_code 维度:
  * 叶子码 (如 "09-02-0010") —— 与叶子行 1:1
  * 父级码 (如 "09-02-0000" / "09-00-0000") —— 与父级小计行 1:1
  * 哨兵 "*" —— 过渡期承载成本汇总的 summary_pending_cost 整项目级语义 (M5 阶段统一)
"""

from __future__ import annotations

import json
import time
from typing import Dict, List, Optional

from ..cost_rollup import code_ancestors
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


def _to_float(v) -> float:
    try:
        return float(str(v or "0").replace(",", "").strip() or 0.0)
    except (TypeError, ValueError):
        return 0.0


class CostCodeOverrideService:
    """覆盖三态切换服务。所有读写都走它, 不要绕过直接 DAO upsert/delete (会丢级联与审计)。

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
                col = reverse_map.get(fk, fk)
                row[col] = val
            if row:
                out[f"cc-{code}"] = row
        return out

    def get(self, project_id: str, cost_code: str, field_key: str) -> Optional[str]:
        rec = self.dao.get(self.org_id, project_id, cost_code, field_key)
        if not rec:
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
        """叶子手改: 写本叶子, 顺手把祖先父级同字段的覆盖一律软删(三态切换之 "叶子改 → 父级公式
        覆盖作废 → 父级回归 Σ 叶子求和")。返回被作废的祖先码列表(可能空)。"""
        ancestors = code_ancestors(cost_code)
        cleared_ancestors = (
            self.dao.soft_delete_many(self.org_id, project_id, ancestors, field_key)
            if ancestors
            else []
        )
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
            extra_cleared=cleared_ancestors,
            kind="set_leaf",
        )
        return cleared_ancestors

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
        """父级手改: 写本父级, 同时**软删该父级所有后代叶子的同字段覆盖**(三态切换之 "父级改 →
        所有后代叶子覆盖清空", owner 2026-06-24 明确"否则叶子=3000/2000 vs 父级=1000 自相矛盾")。

        ``all_descendants`` = 该父级下所有后代叶子码列表(由调用方按 cost_code 字典传入, 服务不
        自己反推 cost_code 树)。返回被清空的后代码列表。
        """
        cleared_descendants = (
            self.dao.soft_delete_many(self.org_id, project_id, all_descendants, field_key)
            if all_descendants
            else []
        )
        # 同时清祖先 (父级覆盖也作废祖先公式覆盖, 防多级公式互踩)
        ancestors = code_ancestors(cost_code)
        cleared_ancestors = (
            self.dao.soft_delete_many(self.org_id, project_id, ancestors, field_key)
            if ancestors
            else []
        )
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
            extra_cleared=cleared_descendants + cleared_ancestors,
            kind="set_parent",
        )
        return cleared_descendants + cleared_ancestors

    def clear(
        self,
        project_id: str,
        cost_code: str,
        field_key: str,
        *,
        user_id: Optional[str] = None,
    ) -> bool:
        """清除单格覆盖 (软删)。不动祖先/后代——其它格各自独立。返回是否真清掉。"""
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
        """编辑前快照: 该项目所有覆盖行(含软删态), 供 SnapshotOverrideEditCommand 撤销时整体恢复。

        父级手改会级联软删后代叶子覆盖, 回写旧值救不回 → 必须先整体快照、撤销时整体写回。
        """
        return list(self.dao.list_for_project(self.org_id, project_id, include_deleted=True))

    def restore_project(self, project_id: str, snapshot: List[Dict]) -> None:
        """把 ``export_project`` 的快照原样写回(撤销用):
          * 快照里活跃的 → upsert 回原值(重新激活);
          * 快照里软删 / 快照里根本没有(=这次编辑后新建/级联清的) 且当前仍活跃 → 软删。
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
                if not fk or val in (None, ""):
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

"""Project-level presenters and edit services for the UI redesign.

This module is intentionally Qt-free.  It reads the local SQLite mirror tables
introduced in Phase 1 and exposes the Phase 4-6 cost summary / project info
behavior as services that the current or future UI can call.
"""

from __future__ import annotations

import json
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Iterable, Mapping

from ..cost_logic import compute_area_metric
from ..db import AuditLogDAO, Database, FlowTransactionDAO, SyncQueueDAO
from ..dynamic_cost import effective_in_dynamic, include_in_dynamic_overrides
from ..master_data_sync import LOCAL_ORG_ID, FlowRecognitionService
from ..schema import record_id_for_key, split_multi_token
from .business_edit_service import CHANGE_ENVELOPE_PAYLOAD_KEY, BusinessEditService

VIEW_COST_SUMMARY = "cost_summary"
VIEW_PROJECT_INFO = "project_info"

FIELD_OVERRIDE_PENDING_COST = "override_pending_cost"
FIELD_OVERRIDE_PENDING_COST_NOTE = "override_pending_cost_note"

# P1 财务单一口径(#5): 加 'user' —— 用户**手动确认**的识别(state='user', 见 split_engine 手改识别)
# 本就应计入成本汇总, 旧集合漏了它 → 成本汇总把这些手动确认叶子当未确认丢掉, 已发生比科目视角少一截
# (真实库 S0042 实测恰差这一笔)。科目视角不按确认状态过滤, 加 'user' 后两边叶子集对齐。
CONFIRMED_PROJECT_STATES = {"confirmed", "suggested", "manual_override", "user"}
PROFILE_EDITABLE_FIELDS = {
    "project_type",
    "cost_owner",
    "latest_progress",
    "area_type",
    "house_type",
    "floor_count",
    "construction_type",
    "zone",
    "occupancy_group",
    "plot_area",
    "main_living_area",
    "main_floor_1_area",
    "main_floor_2_area",
    "main_floor_3_area",
    "main_garage_area",
    "main_porch_area",
    "main_balcony_deck_area",
    "main_exterior_wall_area",
    "main_roof_area",
    "adu_living_area",
    "adu_garage_area",
    "adu_porch_area",
    "adu_balcony_deck_area",
    "adu_exterior_wall_area",
    "adu_roof_area",
    "show_in_cost_summary",
}

COST_SUMMARY_FIXED_FIELDS = (
    "summary_project_id",
    "summary_project_name",
    "summary_project_type",
    "summary_cost_owner",
    "summary_latest_progress",
    "summary_area_type",
    "summary_area",
    "summary_budget_amount",
    "summary_budget_unit_metric",
    "summary_incurred_cost",
    "summary_pending_cost",
    "summary_pending_cost_note",
    "summary_dynamic_cost",
    "summary_dynamic_unit_metric",
    "summary_budget_overrun",
    "summary_paid_amount",
    "summary_paid_dynamic_ratio",
    "summary_remaining_payment",
)


def _emit_perf(label: str, ms: float | None = None, **fields: object) -> None:
    try:
        from costflow.services import perf_log

        perf_log.emit(label, ms, **fields)
    except Exception:
        pass

PROJECT_INFO_FIXED_FIELDS = (
    "project_id",
    "project_number",
    "project_name",
    "project_type",
    "project_cost_owner",
    "project_latest_progress",
    "area_type",
    "house_type",
    "floor_count",
    "main_living_area",
    "main_floor_1_area",
    "main_floor_2_area",
    "main_garage_area",
    "main_porch_area",
    "main_balcony_deck_area",
    "main_exterior_wall_area",
    "main_roof_area",
    "adu_living_area",
    "adu_garage_area",
    "adu_porch_area",
    "adu_balcony_deck_area",
    "adu_exterior_wall_area",
    "adu_roof_area",
    "main_building_area",
    "adu_building_area",
    "building_area",
    "living_area",
    "garage_area",
    "porch_balcony_deck_area",
    "exterior_wall_area",
    "roof_area",
    "show_in_cost_summary",
    "is_sub_row",
)


@dataclass(frozen=True)
class FormulaLineage:
    field_key: str
    label: str
    formula: str
    value: Any
    inputs: Mapping[str, Any] = field(default_factory=dict)
    source_filters: Mapping[str, Any] = field(default_factory=dict)
    included_record_keys: tuple[str, ...] = ()
    included_split_row_ids: tuple[str, ...] = ()
    included_budget_row_ids: tuple[str, ...] = ()
    included_contract_ids: tuple[str, ...] = ()
    included_override_ids: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()


@dataclass(frozen=True)
class PresentedRow:
    row_key: str
    section: str
    values: Mapping[str, Any]
    lineage: Mapping[str, FormulaLineage] = field(default_factory=dict)


@dataclass(frozen=True)
class PresentedView:
    view_key: str
    rows: tuple[PresentedRow, ...]
    hidden_columns: tuple[str, ...] = ()
    custom_columns: tuple[Mapping[str, Any], ...] = ()

    @property
    def confirmed_rows(self) -> tuple[PresentedRow, ...]:
        return tuple(row for row in self.rows if row.section == "confirmed")

    @property
    def unconfirmed_rows(self) -> tuple[PresentedRow, ...]:
        return tuple(row for row in self.rows if row.section == "unconfirmed")


@dataclass(frozen=True)
class CostSummaryFilter:
    cost_owners: frozenset[str] = frozenset()
    project_types: frozenset[str] = frozenset()
    project_ids: frozenset[str] = frozenset()

    @classmethod
    def empty(cls) -> "CostSummaryFilter":
        return cls()

    def matches(self, values: Mapping[str, Any]) -> bool:
        if self.cost_owners and str(values.get("summary_cost_owner") or "") not in self.cost_owners:
            return False
        if (
            self.project_types
            and str(values.get("summary_project_type") or "") not in self.project_types
        ):
            return False
        if self.project_ids and str(values.get("summary_project_id") or "") not in self.project_ids:
            return False
        return True


@dataclass(frozen=True)
class LeafSplitAssignment:
    row_id: str
    record_id: int
    record_key: str
    amount: float
    project_id: str
    source_token: str
    state: str
    method: str
    warning: str = ""

    @property
    def is_confirmed(self) -> bool:
        return bool(self.project_id) and self.state in CONFIRMED_PROJECT_STATES and not self.warning


class ProjectInfoPresenter:
    """Build the Project Info view from project master and project profile."""

    def __init__(self, db: Database, *, org_id: str = LOCAL_ORG_ID):
        self.db = db
        self.org_id = org_id

    def build_view(self) -> PresentedView:
        rows = []
        for project in _project_master_rows(self.db, self.org_id, non_sub_row_only=False):
            profile = _profile_by_project(self.db, self.org_id).get(project["project_id"], {})
            values = project_info_values(project, profile)
            lineage = _project_info_lineage(values)
            rows.append(
                PresentedRow(
                    row_key=str(project["project_id"]),
                    section="confirmed",
                    values=values,
                    lineage=lineage,
                )
            )
        return PresentedView(
            VIEW_PROJECT_INFO,
            tuple(rows),
            hidden_columns=ColumnPreferenceService(self.db, org_id=self.org_id).hidden_columns(
                "local", VIEW_PROJECT_INFO
            ),
            custom_columns=tuple(
                CustomColumnService(self.db, org_id=self.org_id).list_columns(VIEW_PROJECT_INFO)
            ),
        )


class CostSummaryPresenter:
    """Read-only project cost summary presenter for Phase 4."""

    def __init__(self, db: Database, *, org_id: str = LOCAL_ORG_ID):
        self.db = db
        self.org_id = org_id

    def build_view(
        self,
        filters: CostSummaryFilter | None = None,
        *,
        user_id: str = "local",
        include_unconfirmed: bool = True,
        cached_only: bool = False,
    ) -> PresentedView | None:
        """``cached_only=True``: 只取已缓存结果, 缓存未命中返回 None(不在调用线程同步重建)。
        卡顿根治: 底部状态栏的"当前展示金额"用它, 结构性编辑后不为状态栏在 UI 线程卡 18.9s。"""
        from .cache_coordinator import (
            CacheCoordinator,
            CacheKey,
            deserialize_presented_view,
            serialize_presented_view,
        )

        filters = filters or CostSummaryFilter.empty()
        cache_key = _cost_summary_cache_key(filters, user_id, include_unconfirmed)
        coordinator = CacheCoordinator(self.db)
        total_start = time.perf_counter()
        return coordinator.get(
            CacheKey("cost_summary", cache_key),
            lambda: self._timed_build_view_uncached(
                filters,
                user_id=user_id,
                include_unconfirmed=include_unconfirmed,
                total_start=total_start,
            ),
            serializer=serialize_presented_view,
            deserializer=deserialize_presented_view,
            cached_only=cached_only,
        )

    def _timed_build_view_uncached(
        self,
        filters: CostSummaryFilter,
        *,
        user_id: str,
        include_unconfirmed: bool,
        total_start: float,
    ) -> PresentedView:
        try:
            return self._build_view_uncached(
                filters,
                user_id=user_id,
                include_unconfirmed=include_unconfirmed,
            )
        finally:
            _emit_perf("view_build.cost_summary.total", (time.perf_counter() - total_start) * 1000.0)

    def _build_view_uncached(
        self,
        filters: CostSummaryFilter,
        *,
        user_id: str = "local",
        include_unconfirmed: bool = True,
    ) -> PresentedView:
        profiles = _profile_by_project(self.db, self.org_id)
        ui_overrides_by_project = ui_analysis_overrides_by_project(self.db)

        def _show_project(row) -> bool:
            project_id = str(row["project_id"])
            profile = dict(profiles.get(project_id, {}))
            overrides = ui_overrides_by_project.get(project_id, {})
            if str(profile.get("show_in_cost_summary") or "").strip():
                return _effective_show_in_cost_summary(profile) == "是"
            owner_override = str(overrides.get("summary_cost_owner") or "").strip()
            if owner_override:
                profile["cost_owner"] = owner_override
            return _effective_show_in_cost_summary(profile) == "是"

        projects = [
            row
            for row in _project_master_rows(self.db, self.org_id, non_sub_row_only=True)
            if _show_project(row)
        ]
        project_ids = {str(row["project_id"]) for row in projects}
        budgets = _budget_totals(self.db, self.org_id)
        budget_ids = _budget_ids(self.db, self.org_id)
        signed_contracts = _signed_contract_totals(self.db, self.org_id)
        contract_ids = _signed_contract_ids(self.db, self.org_id)
        overrides = _cost_overrides(self.db, self.org_id)
        contract_row_ids = _legacy_contract_row_ids(self.db)
        scoped_record_ids = None
        if filters.project_ids:
            scoped_record_ids = _record_ids_for_projects(self.db, filters.project_ids)
        assignments = _leaf_split_assignments(
            self.db,
            self.org_id,
            project_ids,
            record_ids=scoped_record_ids,
        )
        # owner 2026-06-07: 成本汇总只统计「是否计入动态=是」的取数叶子(按流程类型+状态算默认,
        # 用户可逐行覆盖)。仅在此处(成本汇总)过滤, 不影响共用的 _leaf_split_assignments(科目/合约等)。
        # 按 record_key 关联流程(record_id 可能是哈希; record_key 与流程稳定对应)。
        dyn_overrides = include_in_dynamic_overrides(self.db)
        flow_by_record_key = {
            str(flow.get("record_key") or ""): flow
            for flow in _flow_rows_by_record_id(self.db).values()
        }
        assignments_by_project: dict[str, list[LeafSplitAssignment]] = {}
        unconfirmed: dict[str, list[LeafSplitAssignment]] = {}
        for assignment in assignments:
            flow = flow_by_record_key.get(str(assignment.record_key or ""))
            # 只在能定位到流程、且该流程「不计入动态」时排除; 找不到对应流程则保留(不静默丢钱)。
            if flow is not None and not effective_in_dynamic(
                flow.get("flow_type"),
                flow.get("status"),
                dyn_overrides.get(int(assignment.record_id or 0)),
            ):
                continue
            if assignment.is_confirmed:
                assignments_by_project.setdefault(assignment.project_id, []).append(assignment)
            else:
                key = assignment.source_token or "(blank)"
                unconfirmed.setdefault(key, []).append(assignment)

        # P1 财务单一口径(#5/#7): 逐项目算**承诺口径已发生**(复用上面已按 计入动态+已确认 过滤好的
        # assignments_by_project), 传给 _summary_row 替换旧"签约+未签直付"口径, 使成本汇总/状态栏与科目一致。
        # owner 2026-06-26 (560 报障): per_code_out 顺手收每(项目,码)已发生 + 加载每(项目,码) own 预算 →
        # 逐项目 Σ二级 待发生/超支/结余(与科目视角同口径), 取代旧项目总额 max(0,预算−已发生)。
        incurred_by_code: dict = {}
        commitment_incurred = _commitment_incurred_by_project(
            self.db, self.org_id, assignments_by_project, per_code_out=incurred_by_code
        )
        try:
            from costflow.cost_code import load_cost_codes_from_db

            _cc_idx = load_cost_codes_from_db(self.db, self.org_id)
        except Exception:  # noqa: BLE001 — 字典取数失败 → 无逐码预算, 待发生回退总额口径
            _cc_idx = None
        budget_own_by_code = (
            _budget_own_by_project_code(self.db, self.org_id, _cc_idx)
            if _cc_idx is not None
            else {}
        )
        rows: list[PresentedRow] = []
        for project in projects:
            project_id = str(project["project_id"])
            _l3 = _proj_level_three(
                incurred_by_code.get(project_id, {}), budget_own_by_code.get(project_id, {})
            )
            values, lineage = self._summary_row(
                project,
                profiles.get(project_id, {}),
                budgets.get(project_id, 0.0),
                tuple(budget_ids.get(project_id, ())),
                signed_contracts.get(project_id, 0.0),
                tuple(contract_ids.get(project_id, ())),
                overrides.get(project_id, {}),
                assignments_by_project.get(project_id, []),
                contract_row_ids,
                ui_row_overrides=ui_overrides_by_project.get(project_id, {}),
                commitment_incurred=commitment_incurred.get(project_id),
                level_three=_l3,
            )
            if filters.matches(values):
                rows.append(
                    PresentedRow(
                        row_key=project_id,
                        section="confirmed",
                        values=values,
                        lineage=lineage,
                    )
                )

        if include_unconfirmed:
            for token, token_assignments in sorted(
                unconfirmed.items(), key=lambda item: item[0].casefold()
            ):
                rows.append(self._unconfirmed_row(token, token_assignments))

        return PresentedView(
            VIEW_COST_SUMMARY,
            tuple(rows),
            hidden_columns=ColumnPreferenceService(self.db, org_id=self.org_id).hidden_columns(
                user_id, VIEW_COST_SUMMARY
            ),
            custom_columns=tuple(
                CustomColumnService(self.db, org_id=self.org_id).list_columns(VIEW_COST_SUMMARY)
            ),
        )

    def _summary_row(
        self,
        project: Mapping[str, Any],
        profile: Mapping[str, Any],
        budget_amount: float,
        budget_row_ids: tuple[str, ...],
        signed_contract_amount: float,
        contract_ids: tuple[str, ...],
        overrides: Mapping[str, Mapping[str, Any]],
        assignments: list[LeafSplitAssignment],
        contract_row_ids: set[str],
        *,
        ui_row_overrides: Mapping[str, str] | None = None,
        commitment_incurred: float | None = None,
        level_three: "tuple | None" = None,
    ) -> tuple[dict[str, Any], dict[str, FormulaLineage]]:
        project_id = str(project["project_id"])
        ui_row_overrides = ui_row_overrides or {}
        info_values = project_info_values(project, profile)
        area_type = _normalize_area_type(profile.get("area_type") or "building_area")
        area = _to_float(info_values.get(area_type))
        budget_unit_metric = _metric_or_none(budget_amount, area)
        paid_amount = round(sum(item.amount for item in assignments), 2)
        uncontracted = round(
            sum(item.amount for item in assignments if item.row_id not in contract_row_ids),
            2,
        )
        # P1 财务单一口径(#5/#7): 已发生改用**承诺口径**(=科目视角同源, 复用 match_contracts +
        # contract_incurred_amount), 替代旧的"签约额+未签直付"——两者结构不同(科目=每合同每码取大、
        # 成本汇总=总额级两项相加), 致同项目已发生 成本汇总 ≠ 科目。commitment_incurred=None 时回退旧
        # 口径(测试 fixture / 无台账场景零回归)。signed_contract_amount/uncontracted 仅留作 lineage 展示。
        if commitment_incurred is not None:
            incurred_cost = round(commitment_incurred, 2)
        else:
            incurred_cost = round(signed_contract_amount + uncontracted, 2)
        pending_override = overrides.get(FIELD_OVERRIDE_PENDING_COST)
        pending_note_override = overrides.get(FIELD_OVERRIDE_PENDING_COST_NOTE)
        _has_pending_override = bool(pending_override and not pending_override.get("is_deleted"))
        # owner 2026-06-26 (560 报障): 待发生/超支/结余 = **Σ二级**(level_three, 与科目视角同口径), 取代旧
        # 项目总额 max(0,预算−已发生)——整体超支(已发生>预算)的项目会被夹成 0(560 根因)。level_three=None
        # (老调用/无逐码数据) 或 用户手改了项目级待发生(override) → 回退旧项目总额口径。
        _use_l3 = level_three is not None and not _has_pending_override
        if _use_l3:
            default_pending_cost = round(_to_float(level_three[0]), 2)
        else:
            default_pending_cost = round(max(budget_amount - incurred_cost, 0.0), 2)
        pending_cost = (
            _to_float(pending_override.get("override_value"))
            if _has_pending_override
            else default_pending_cost
        )
        pending_cost = round(pending_cost, 2)
        dynamic_cost = round(incurred_cost + pending_cost, 2)
        dynamic_unit_metric = _metric_or_none(dynamic_cost, area)
        # owner 2026-06-24 规则 3+4: 超支/结余 严格 > 拆两列(数值版便于卡片/状态栏求和)。
        # 560: 无手改时取 Σ二级(level_three), 与科目视角逐项目一致; 手改/无逐码数据时按项目总额 dynamic vs 预算。
        if _use_l3:
            budget_overrun = round(_to_float(level_three[1]), 2)
            budget_surplus = round(_to_float(level_three[2]), 2)
        else:
            budget_overrun = round(max(dynamic_cost - budget_amount, 0.0), 2)
            budget_surplus = round(max(budget_amount - dynamic_cost, 0.0), 2)
        paid_dynamic_ratio = None if dynamic_cost == 0 else paid_amount / dynamic_cost
        remaining_payment = round(dynamic_cost - paid_amount, 2)
        values = {
            "summary_project_id": project_id,
            "summary_project_name": project.get("project_name") or "",
            "summary_project_type": _summary_field_with_ui_override(
                ui_row_overrides, "summary_project_type", profile.get("project_type")
            ),
            "summary_cost_owner": _summary_field_with_ui_override(
                ui_row_overrides, "summary_cost_owner", profile.get("cost_owner")
            ),
            "summary_latest_progress": _summary_field_with_ui_override(
                ui_row_overrides, "summary_latest_progress", profile.get("latest_progress")
            ),
            "summary_area_type": area_type,
            "summary_area": area if area else None,
            "summary_budget_amount": round(budget_amount, 2),
            "summary_budget_unit_metric": budget_unit_metric,
            "summary_incurred_cost": incurred_cost,
            "summary_pending_cost": pending_cost,
            "summary_pending_cost_note": (
                pending_note_override.get("override_value")
                if pending_note_override and not pending_note_override.get("is_deleted")
                else ""
            ),
            "summary_dynamic_cost": dynamic_cost,
            "summary_dynamic_unit_metric": dynamic_unit_metric,
            "summary_budget_overrun": budget_overrun,
            # owner 2026-06-24 大改造规则 5/6/7 (跨视角统一): 成本汇总加 summary_budget_surplus, 与
            # summary_budget_overrun 严格互斥 (任一时刻最多一个 > 0)。
            "summary_budget_surplus": budget_surplus,
            "summary_paid_amount": paid_amount,
            "summary_paid_dynamic_ratio": paid_dynamic_ratio,
            "summary_remaining_payment": remaining_payment,
            "signed_contract_amount": round(signed_contract_amount, 2),
            "uncontracted_direct_payment_amount": uncontracted,
            "default_pending_cost": default_pending_cost,
            # Backward-compatible aliases for the older static grid column names.
            "summary_budget": round(budget_amount, 2),
            "summary_unincurred_cost": pending_cost,
            "summary_paid": paid_amount,
            "summary_remain": remaining_payment,
            "summary_payment_ratio": paid_dynamic_ratio,
            "summary_over_budget": budget_overrun,
            "summary_area_unit_cost": dynamic_unit_metric,
        }
        split_ids = tuple(item.row_id for item in assignments)
        record_keys = tuple(
            dict.fromkeys(item.record_key for item in assignments if item.record_key)
        )
        override_ids = tuple(
            str(row.get("id"))
            for row in (pending_override, pending_note_override)
            if row and row.get("id")
        )
        lineage = {
            "summary_budget_amount": FormulaLineage(
                "summary_budget_amount",
                "Budget Amount",
                "sum(budget_rows.budget_amount where project_id = project_id)",
                values["summary_budget_amount"],
                {"project_id": project_id},
                included_budget_row_ids=budget_row_ids,
            ),
            "summary_incurred_cost": FormulaLineage(
                "summary_incurred_cost",
                "Incurred Cost",
                "signed_contract_amount + uncontracted_direct_payment_amount",
                incurred_cost,
                {
                    "signed_contract_amount": signed_contract_amount,
                    "uncontracted_direct_payment_amount": uncontracted,
                },
                included_record_keys=record_keys,
                included_split_row_ids=split_ids,
                included_contract_ids=contract_ids,
            ),
            "summary_pending_cost": FormulaLineage(
                "summary_pending_cost",
                "Pending Cost",
                "override_pending_cost else max(summary_budget_amount - summary_incurred_cost, 0)",
                pending_cost,
                {
                    "budget_amount": budget_amount,
                    "incurred_cost": incurred_cost,
                    "default_pending_cost": default_pending_cost,
                    "override_pending_cost": pending_override.get("override_value")
                    if pending_override
                    else None,
                },
                included_override_ids=override_ids,
            ),
            "summary_dynamic_cost": FormulaLineage(
                "summary_dynamic_cost",
                "Dynamic Cost",
                "summary_incurred_cost + summary_pending_cost",
                dynamic_cost,
                {"incurred_cost": incurred_cost, "pending_cost": pending_cost},
            ),
            "summary_paid_amount": FormulaLineage(
                "summary_paid_amount",
                "Paid Amount",
                "sum(leaf split_amount where project matches current project)",
                paid_amount,
                {"leaf_split_count": len(assignments)},
                included_record_keys=record_keys,
                included_split_row_ids=split_ids,
            ),
            "summary_area": FormulaLineage(
                "summary_area",
                "Area",
                "building_area if project_area_type=building_area else living_area",
                values["summary_area"],
                {
                    "area_type": area_type,
                    "building_area": info_values["building_area"],
                    "living_area": info_values["living_area"],
                },
                warnings=() if area else ("area is blank or zero",),
            ),
        }
        return values, lineage

    def _unconfirmed_row(self, token: str, assignments: list[LeafSplitAssignment]) -> PresentedRow:
        paid_amount = round(sum(item.amount for item in assignments), 2)
        values = {
            "summary_project_id": "",
            # 两层: 未确认行按其「识别项目名称」字面值标注(各成一行, 无合成桶)。
            "summary_project_name": "(未填写项目)" if token == "(blank)" else token,
            "summary_paid_amount": paid_amount,
            "summary_paid": paid_amount,
            "uncontracted_direct_payment_amount": paid_amount,
        }
        return PresentedRow(
            row_key=f"unconfirmed:{token}",
            section="unconfirmed",
            values=values,
            lineage={
                "summary_paid_amount": FormulaLineage(
                    "summary_paid_amount",
                    "Unconfirmed Paid Amount",
                    "sum(leaf split_amount for unconfirmed source token)",
                    paid_amount,
                    {"source_project_token": token},
                    included_record_keys=tuple(
                        dict.fromkeys(item.record_key for item in assignments if item.record_key)
                    ),
                    included_split_row_ids=tuple(item.row_id for item in assignments),
                    warnings=tuple(
                        dict.fromkeys(item.warning for item in assignments if item.warning)
                    ),
                )
            },
        )


class ProjectProfileService:
    """Writable project profile API for Phase 5/6 editable fields."""

    def __init__(self, db: Database, *, org_id: str = LOCAL_ORG_ID):
        self.db = db
        self.org_id = org_id
        self.audit = AuditLogDAO(db)
        self.sync_queue = SyncQueueDAO(db)
        self.business_edits = BusinessEditService(db, org_id=org_id)

    def update_field(
        self,
        project_id: str,
        field_key: str,
        value: Any,
        *,
        user_id: str = "local",
        source_window: str = VIEW_COST_SUMMARY,
    ) -> None:
        if field_key not in PROFILE_EDITABLE_FIELDS:
            raise ValueError(f"{field_key} is not editable on project_profile")
        if field_key == "area_type":
            value = _normalize_area_type(value)
        old_row = self.db.fetchone(
            f"SELECT {field_key}, revision FROM cloud_project_profile WHERE org_id=? AND project_id=?",
            (self.org_id, project_id),
        )
        old_value = "" if old_row is None else old_row[field_key]
        base_revision = None if old_row is None else int(old_row["revision"] or 0)
        now = str(time.time())
        self.db.execute(
            f"""
            INSERT INTO cloud_project_profile(org_id, project_id, {field_key}, created_at, updated_at)
            VALUES(?,?,?,?,?)
            ON CONFLICT(org_id, project_id) DO UPDATE SET
                {field_key}=excluded.{field_key},
                updated_at=excluded.updated_at,
                revision=revision + 1,
                is_deleted=0,
                deleted_at=NULL
            """,
            (self.org_id, project_id, value, now, now),
        )
        self.audit.append(
            entity_type="project_profile",
            entity_key=project_id,
            field_key=field_key,
            old_value=_stringify(old_value),
            new_value=_stringify(value),
            action="update",
            source_window=source_window,
            created_by=user_id,
        )
        payload = {"org_id": self.org_id, "project_id": project_id, field_key: value}
        envelope = self.business_edits.mirror_update(
            entity_type="project_profile",
            entity_key=project_id,
            primary_key={"org_id": self.org_id, "project_id": project_id},
            patch={field_key: value},
            actor_user_id=user_id,
            action="project_profile.update_field",
            project_id=project_id,
            base_revision=base_revision,
            source_module="costflow.services.project_views.ProjectProfileService.update_field",
        )
        payload[CHANGE_ENVELOPE_PAYLOAD_KEY] = self.business_edits.payload(envelope)
        self.sync_queue.enqueue(
            entity_type="project_profile",
            entity_key=project_id,
            action="upsert",
            payload=payload,
        )

    def set_pending_cost_override(
        self,
        project_id: str,
        value: Any,
        *,
        note: str = "",
        default_value_at_edit: Any = "",
        user_id: str = "local",
    ) -> None:
        self._upsert_override(
            project_id,
            FIELD_OVERRIDE_PENDING_COST,
            value,
            default_value_at_edit=default_value_at_edit,
            reason=note,
            user_id=user_id,
        )
        if note:
            self._upsert_override(
                project_id,
                FIELD_OVERRIDE_PENDING_COST_NOTE,
                note,
                default_value_at_edit="",
                reason=note,
                user_id=user_id,
            )

    def set_pending_cost_note(self, project_id: str, note: str, *, user_id: str = "local") -> None:
        self._upsert_override(
            project_id,
            FIELD_OVERRIDE_PENDING_COST_NOTE,
            note,
            default_value_at_edit="",
            reason=note,
            user_id=user_id,
        )

    def _upsert_override(
        self,
        project_id: str,
        field_key: str,
        value: Any,
        *,
        default_value_at_edit: Any,
        reason: str,
        user_id: str,
    ) -> None:
        old_row = self.db.fetchone(
            """
            SELECT override_value, revision FROM cloud_project_cost_overrides
            WHERE org_id=? AND project_id=? AND field_key=?
            """,
            (self.org_id, project_id, field_key),
        )
        old_value = "" if old_row is None else old_row["override_value"]
        base_revision = None if old_row is None else int(old_row["revision"] or 0)
        # S2 集中写入闸(#50 批4·服务层): 同一项目覆盖内容全等重写 → **跳 mirror 写 + 跳 sync enqueue**
        # (去同步 churn), 但**审计照旧不变**(本就每次编辑都 append 含 no-op, 不动审计覆盖, 守 owner 审计铁律)。
        # 业务列 = override_value/default_value_at_edit/reason/is_deleted(is_deleted=0 → 软删态因不等而复活)。
        from costflow.services import mirror_write

        resulting = {
            "override_value": _stringify(value),
            "default_value_at_edit": _stringify(default_value_at_edit),
            "reason": reason,
            "is_deleted": 0,
        }
        skip, chash = mirror_write.evaluate_upsert(
            self.db,
            "cloud_project_cost_overrides",
            "org_id=? AND project_id=? AND field_key=?",
            (self.org_id, project_id, field_key),
            resulting,
        )
        now = str(time.time())
        if not skip:
            self.db.execute(
                """
                INSERT INTO cloud_project_cost_overrides(
                    org_id, project_id, field_key, override_value, default_value_at_edit,
                    reason, created_at, updated_at, is_deleted, deleted_at, content_hash
                ) VALUES(?,?,?,?,?,?,?,?,0,NULL,?)
                ON CONFLICT(org_id, project_id, field_key) DO UPDATE SET
                    override_value=excluded.override_value,
                    default_value_at_edit=excluded.default_value_at_edit,
                    reason=excluded.reason,
                    updated_at=excluded.updated_at,
                    revision=revision + 1,
                    is_deleted=0,
                    deleted_at=NULL,
                    content_hash=excluded.content_hash
                """,
                (
                    self.org_id,
                    project_id,
                    field_key,
                    _stringify(value),
                    _stringify(default_value_at_edit),
                    reason,
                    now,
                    now,
                    chash,
                ),
            )
        self.audit.append(
            entity_type="project_cost_override",
            entity_key=f"{project_id}:{field_key}",
            field_key=field_key,
            old_value=_stringify(old_value),
            new_value=_stringify(value),
            action="upsert",
            source_window=VIEW_COST_SUMMARY,
            created_by=user_id,
        )
        if not skip:
            payload = {
                "org_id": self.org_id,
                "project_id": project_id,
                "field_key": field_key,
                "override_value": _stringify(value),
                "default_value_at_edit": _stringify(default_value_at_edit),
                "reason": reason,
            }
            envelope = self.business_edits.mirror_update(
                entity_type="project_cost_override",
                entity_key=f"{project_id}:{field_key}",
                primary_key={
                    "org_id": self.org_id,
                    "project_id": project_id,
                    "field_key": field_key,
                },
                patch={
                    "override_value": _stringify(value),
                    "default_value_at_edit": _stringify(default_value_at_edit),
                    "reason": reason,
                },
                actor_user_id=user_id,
                action="project_cost_override.upsert",
                project_id=project_id,
                base_revision=base_revision,
                reason=reason,
                source_module="costflow.services.project_views.ProjectProfileService._upsert_override",
            )
            payload[CHANGE_ENVELOPE_PAYLOAD_KEY] = self.business_edits.payload(envelope)
            self.sync_queue.enqueue(
                entity_type="project_cost_override",
                entity_key=f"{project_id}:{field_key}",
                action="upsert",
                payload=payload,
            )


class ColumnPreferenceService:
    """Persist show/hide preferences per user and view."""

    def __init__(self, db: Database, *, org_id: str = LOCAL_ORG_ID):
        self.db = db
        self.org_id = org_id
        self.sync_queue = SyncQueueDAO(db)  # 全量上云: 列偏好镜像同步

        self.business_edits = BusinessEditService(db, org_id=org_id)

    def set_hidden_columns(
        self, user_id: str, view_key: str, hidden_columns: Iterable[str]
    ) -> None:
        prefs = self.view_preferences(user_id, view_key)
        prefs["hidden_columns"] = tuple(str(col) for col in hidden_columns if col)
        self.set_view_preferences(user_id, view_key, prefs)

    def hidden_columns(self, user_id: str, view_key: str) -> tuple[str, ...]:
        return tuple(self.view_preferences(user_id, view_key).get("hidden_columns") or ())

    def view_preferences(self, user_id: str, view_key: str) -> dict:
        row = self.db.fetchone(
            """
            SELECT preferences_json FROM cloud_user_column_preferences
            WHERE org_id=? AND user_id=? AND view_key=? AND is_deleted=0
            """,
            (self.org_id, user_id, view_key),
        )
        if not row:
            return {}
        try:
            payload = json.loads(row["preferences_json"] or "{}")
        except json.JSONDecodeError:
            return {}
        hidden = payload.get("hidden_columns") or ()
        return {
            **payload,
            "hidden_columns": tuple(str(col) for col in hidden if col),
        }

    def set_view_preferences(self, user_id: str, view_key: str, preferences: dict) -> None:
        hidden = sorted({str(col) for col in preferences.get("hidden_columns") or () if col})
        payload = {k: v for k, v in preferences.items() if k != "hidden_columns"}
        payload["hidden_columns"] = hidden
        blob = json.dumps(payload, ensure_ascii=False, sort_keys=True)
        # S2 集中写入闸(#50 批5): 列偏好内容全等重写 → 早返不写/不入队/不重盖(列偏好在切视角/同步拉时常重写
        # 同值, 去 churn)。无审计路径(ColumnPreferenceService 只有 sync_queue), 故 no-op 可直接早返。
        from costflow.services import mirror_write

        skip, chash = mirror_write.evaluate_upsert(
            self.db,
            "cloud_user_column_preferences",
            "org_id=? AND user_id=? AND view_key=?",
            (self.org_id, user_id, view_key),
            {"preferences_json": blob, "is_deleted": 0},
        )
        if skip:
            return
        old_row = self.db.fetchone(
            """
            SELECT revision FROM cloud_user_column_preferences
            WHERE org_id=? AND user_id=? AND view_key=?
            """,
            (self.org_id, user_id, view_key),
        )
        base_revision = None if old_row is None else int(old_row["revision"] or 0)
        now = str(time.time())
        self.db.execute(
            """
            INSERT INTO cloud_user_column_preferences(
                org_id, user_id, view_key, preferences_json, created_at, updated_at, content_hash
            ) VALUES(?,?,?,?,?,?,?)
            ON CONFLICT(org_id, user_id, view_key) DO UPDATE SET
                preferences_json=excluded.preferences_json,
                updated_at=excluded.updated_at,
                revision=revision + 1,
                is_deleted=0,
                deleted_at=NULL,
                content_hash=excluded.content_hash
            """,
            (self.org_id, user_id, view_key, blob, now, now, chash),
        )
        self.sync_queue.enqueue(
            entity_type="user_column_pref",
            entity_key=f"{user_id}:{view_key}",
            action="upsert",
            payload={
                "org_id": self.org_id,
                "user_id": user_id,
                "view_key": view_key,
                CHANGE_ENVELOPE_PAYLOAD_KEY: self.business_edits.payload(
                    self.business_edits.mirror_update(
                        entity_type="user_column_pref",
                        entity_key=f"{user_id}:{view_key}",
                        primary_key={
                            "org_id": self.org_id,
                            "user_id": user_id,
                            "view_key": view_key,
                        },
                        patch={"preferences_json": blob},
                        actor_user_id=user_id,
                        action="user_column_pref.set_view_preferences",
                        base_revision=base_revision,
                        source_module=(
                            "costflow.services.project_views."
                            "ColumnPreferenceService.set_view_preferences"
                        ),
                    )
                ),
            },
        )

    def header_channel(self, user_id: str, view_key: str) -> tuple[dict, dict]:
        prefs = self.view_preferences(user_id, view_key)
        from costflow.services.grid_filter_sort import (
            deserialize_header_filters,
            deserialize_header_sorts,
        )

        filters = deserialize_header_filters(prefs.get("header_filters") or {})
        sorts = deserialize_header_sorts(prefs.get("header_sorts") or [])
        return filters, sorts

    def set_header_channel(
        self,
        user_id: str,
        view_key: str,
        *,
        header_filters: dict | None = None,
        header_sorts: dict | None = None,
    ) -> None:
        from costflow.services.grid_filter_sort import (
            serialize_header_filters,
            serialize_header_sorts,
        )

        prefs = self.view_preferences(user_id, view_key)
        if header_filters is not None:
            prefs["header_filters"] = serialize_header_filters(header_filters)
        if header_sorts is not None:
            prefs["header_sorts"] = serialize_header_sorts(header_sorts)
        self.set_view_preferences(user_id, view_key, prefs)

    def clear_filters(self) -> CostSummaryFilter:
        return CostSummaryFilter.empty()


class CustomColumnService:
    """View-scoped custom column definitions."""

    def __init__(self, db: Database, *, org_id: str = LOCAL_ORG_ID):
        self.db = db
        self.org_id = org_id
        self.audit = AuditLogDAO(db)
        self.sync_queue = SyncQueueDAO(db)  # 全量上云: 自定义列定义镜像同步

        self.business_edits = BusinessEditService(db, org_id=org_id)

    def _enqueue_custom_column(
        self,
        view_key: str,
        column_key: str,
        *,
        actor_user_id: str,
        action_name: str,
        patch: Mapping[str, Any],
        base_revision: int | None,
    ) -> None:
        self.sync_queue.enqueue(
            entity_type="custom_column",
            entity_key=f"{view_key}:{column_key}",
            action="upsert",
            payload={
                "org_id": self.org_id,
                "view_key": view_key,
                "column_key": column_key,
                CHANGE_ENVELOPE_PAYLOAD_KEY: self.business_edits.payload(
                    self.business_edits.mirror_update(
                        entity_type="custom_column",
                        entity_key=f"{view_key}:{column_key}",
                        primary_key={
                            "org_id": self.org_id,
                            "view_key": view_key,
                            "column_key": column_key,
                        },
                        patch=patch,
                        actor_user_id=actor_user_id,
                        action=action_name,
                        base_revision=base_revision,
                        source_module=(
                            "costflow.services.project_views."
                            "CustomColumnService._enqueue_custom_column"
                        ),
                    )
                ),
            },
        )

    def add_column(
        self,
        view_key: str,
        column_key: str,
        label: str,
        *,
        value_type: str = "text",
        order_index: int = 1000,
        created_by: str = "local",
    ) -> None:
        if column_key in fixed_columns_for_view(view_key):
            raise ValueError(f"{column_key} is a fixed column")
        # S2 集中写入闸(#50 批6·服务层): 同一列定义内容全等重写(同步拉/重导常见)→ 只跳 mirror 写+enqueue,
        # 审计照旧不变(范本同批4/批5)。业务列 = ON CONFLICT 实际覆盖的 label/value_type/order_index/is_deleted;
        # created_by/is_fixed 是 set-once 不在 ON CONFLICT SET(保留现值)→ 不纳入比较。
        from costflow.services import mirror_write

        resulting = {
            "label": label,
            "value_type": value_type,
            "order_index": int(order_index),
            "is_deleted": 0,
        }
        skip, chash = mirror_write.evaluate_upsert(
            self.db,
            "cloud_custom_columns",
            "org_id=? AND view_key=? AND column_key=?",
            (self.org_id, view_key, column_key),
            resulting,
        )
        old_row = self.db.fetchone(
            """
            SELECT revision FROM cloud_custom_columns
            WHERE org_id=? AND view_key=? AND column_key=?
            """,
            (self.org_id, view_key, column_key),
        )
        base_revision = None if old_row is None else int(old_row["revision"] or 0)
        now = str(time.time())
        if not skip:
            self.db.execute(
                """
                INSERT INTO cloud_custom_columns(
                    org_id, view_key, column_key, label, value_type, order_index,
                    created_by, is_fixed, created_at, updated_at, is_deleted, deleted_at, content_hash
                ) VALUES(?,?,?,?,?,?,?,?,?,?,0,NULL,?)
                ON CONFLICT(org_id, view_key, column_key) DO UPDATE SET
                    label=excluded.label,
                    value_type=excluded.value_type,
                    order_index=excluded.order_index,
                    updated_at=excluded.updated_at,
                    is_deleted=0,
                    deleted_at=NULL,
                    content_hash=excluded.content_hash
                """,
                (
                    self.org_id,
                    view_key,
                    column_key,
                    label,
                    value_type,
                    int(order_index),
                    created_by,
                    0,
                    now,
                    now,
                    chash,
                ),
            )
        self.audit.append(
            entity_type="custom_column",
            entity_key=f"{view_key}:{column_key}",
            field_key="column_key",
            old_value="",
            new_value=column_key,
            action="upsert",
            source_window=view_key,
            created_by=created_by,
        )
        if not skip:
            self._enqueue_custom_column(
                view_key,
                column_key,
                actor_user_id=created_by,
                action_name="custom_column.add_column",
                patch={
                    "label": label,
                    "value_type": value_type,
                    "order_index": int(order_index),
                    "is_deleted": 0,
                },
                base_revision=base_revision,
            )

    def soft_delete_column(self, view_key: str, column_key: str, *, user_id: str = "local") -> None:
        if column_key in fixed_columns_for_view(view_key):
            raise ValueError(f"{column_key} is a fixed column and cannot be deleted")
        row = self.db.fetchone(
            """
            SELECT is_fixed, revision FROM cloud_custom_columns
            WHERE org_id=? AND view_key=? AND column_key=?
            """,
            (self.org_id, view_key, column_key),
        )
        if row and bool(row["is_fixed"]):
            raise ValueError(f"{column_key} is a fixed column and cannot be deleted")
        base_revision = None if row is None else int(row["revision"] or 0)
        self.db.execute(
            """
            UPDATE cloud_custom_columns SET
                is_deleted=1,
                deleted_at=?,
                updated_at=?,
                revision=revision + 1
            WHERE org_id=? AND view_key=? AND column_key=?
            """,
            (str(time.time()), str(time.time()), self.org_id, view_key, column_key),
        )
        self.audit.append(
            entity_type="custom_column",
            entity_key=f"{view_key}:{column_key}",
            field_key="is_deleted",
            old_value="0",
            new_value="1",
            action="soft_delete",
            source_window=view_key,
            created_by=user_id,
        )
        self._enqueue_custom_column(
            view_key,
            column_key,
            actor_user_id=user_id,
            action_name="custom_column.soft_delete",
            patch={"is_deleted": 1},
            base_revision=base_revision,
        )

    def list_columns(self, view_key: str, *, include_deleted: bool = False) -> list[dict[str, Any]]:
        where_deleted = "" if include_deleted else "AND is_deleted=0"
        rows = self.db.fetchall(
            f"""
            SELECT * FROM cloud_custom_columns
            WHERE org_id=? AND view_key=? {where_deleted}
            ORDER BY order_index ASC, column_key ASC
            """,
            (self.org_id, view_key),
        )
        return [{key: row[key] for key in row.keys()} for row in rows]


class ProjectMappingService:
    """Data-layer API for the source project token mapping editor."""

    def __init__(
        self,
        db: Database,
        *,
        org_id: str = LOCAL_ORG_ID,
        recognition_service: FlowRecognitionService | None = None,
        business_api_client: Any | None = None,
    ):
        self.db = db
        self.org_id = org_id
        self.recognition_service = recognition_service
        self.audit = AuditLogDAO(db)
        self.sync_queue = SyncQueueDAO(db)
        self.business_edits = BusinessEditService(db, org_id=org_id)
        self.business_api_client = business_api_client

    def add_token_to_project(
        self,
        source_project_token: str,
        project_id: str,
        *,
        user_id: str = "local",
    ) -> None:
        if self.business_api_client is not None:
            self._commit_authoritative_mapping(
                "bind", source_project_token, project_id=project_id
            )
            return
        project = self.db.fetchone(
            """
            SELECT project_name FROM cloud_project_master
            WHERE org_id=? AND project_id=? AND is_deleted=0
            """,
            (self.org_id, project_id),
        )
        if not project:
            raise ValueError(f"Project {project_id} does not exist in project master")
        self._upsert_mapping(
            source_project_token,
            project_id,
            state="manual_override",
            method="manual",
            confidence=1.0,
            user_id=user_id,
        )
        affected = self._affected_flow_rows(source_project_token)
        dao = FlowTransactionDAO(self.db)
        for row in affected:
            dao.update_project_recognition(
                str(row["record_key"]),
                project_id=project_id,
                project_name=project["project_name"] or "",
                state="manual_override",
                method="manual",
                score=1.0,
            )
        self.audit.append(
            entity_type="project_mapping",
            entity_key=source_project_token,
            field_key="project_id",
            old_value="",
            new_value=project_id,
            action="add_token",
            source_window=VIEW_COST_SUMMARY,
            created_by=user_id,
            payload={"affected_record_keys": [row["record_key"] for row in affected]},
        )

    def remove_token_from_project(
        self,
        source_project_token: str,
        *,
        user_id: str = "local",
    ) -> None:
        if self.business_api_client is not None:
            self._commit_authoritative_mapping("unbind", source_project_token)
            return
        self._upsert_mapping(
            source_project_token,
            "",
            state="unmatched",
            method="manual",
            confidence=0.0,
            user_id=user_id,
        )
        affected = self._affected_flow_rows(source_project_token)
        dao = FlowTransactionDAO(self.db)
        for row in affected:
            dao.update_project_recognition(
                str(row["record_key"]),
                project_id="",
                project_name="",
                state="unmatched",
                method="manual",
                score=0.0,
            )
        self.audit.append(
            entity_type="project_mapping",
            entity_key=source_project_token,
            field_key="project_id",
            old_value="",
            new_value="",
            action="remove_token",
            source_window=VIEW_COST_SUMMARY,
            created_by=user_id,
            payload={"affected_record_keys": [row["record_key"] for row in affected]},
        )

    def restore_automatic_recognition(
        self,
        source_project_token: str,
        *,
        user_id: str = "local",
    ) -> None:
        if self.business_api_client is not None:
            self._commit_authoritative_mapping("restore_automatic", source_project_token)
            return
        now = str(time.time())
        old_row = self.db.fetchone(
            """
            SELECT revision FROM cloud_project_mapping
            WHERE org_id=? AND source_project_token=?
            """,
            (self.org_id, source_project_token),
        )
        base_revision = None if old_row is None else int(old_row["revision"] or 0)
        self.db.execute(
            """
            UPDATE cloud_project_mapping SET
                mapping_state='suggested',
                mapping_method='automatic',
                is_deleted=1,
                deleted_at=?,
                updated_at=?,
                revision=revision + 1
            WHERE org_id=? AND source_project_token=?
            """,
            (now, now, self.org_id, source_project_token),
        )
        affected = self._affected_flow_rows(source_project_token)
        dao = FlowTransactionDAO(self.db)
        for row in affected:
            if self.recognition_service is None:
                dao.update_project_recognition(
                    str(row["record_key"]),
                    project_id="",
                    project_name="",
                    state="unmatched",
                    method="automatic_restore_pending",
                    score=0.0,
                )
                continue
            result = self.recognition_service.recognize_project(dict(row))
            dao.update_project_recognition(
                str(row["record_key"]),
                project_id=result.project_id,
                project_name=result.project_name,
                state=result.state,
                method=result.method,
                score=result.score,
            )
        self.audit.append(
            entity_type="project_mapping",
            entity_key=source_project_token,
            field_key="mapping_state",
            old_value="manual_override",
            new_value="automatic",
            action="restore_automatic",
            source_window=VIEW_COST_SUMMARY,
            created_by=user_id,
            payload={"affected_record_keys": [row["record_key"] for row in affected]},
        )
        self.sync_queue.enqueue(
            entity_type="project_mapping",
            entity_key=source_project_token,
            action="delete",
            payload={
                "org_id": self.org_id,
                "source_project_token": source_project_token,
                CHANGE_ENVELOPE_PAYLOAD_KEY: self.business_edits.payload(
                    self.business_edits.mirror_update(
                        entity_type="project_mapping",
                        entity_key=source_project_token,
                        primary_key={
                            "org_id": self.org_id,
                            "source_project_token": source_project_token,
                        },
                        patch={"is_deleted": 1, "mapping_state": "suggested"},
                        actor_user_id=user_id,
                        action="project_mapping.restore_automatic",
                        base_revision=base_revision,
                        source_module=(
                            "costflow.services.project_views."
                            "ProjectMappingService.restore_automatic_recognition"
                        ),
                    )
                ),
            },
        )

    def _commit_authoritative_mapping(
        self,
        operation: str,
        source_project_token: str,
        *,
        project_id: str = "",
    ) -> None:
        """Commit through the API, then require its canonical mapping snapshot.

        The desktop mirror and sync queue are deliberately not touched on this
        path.  The returned mutation carries affected sources and projection
        refresh jobs; the conditional read verifies the resulting revision for
        the editor before its caller repaints.
        """
        token = _clean_token(source_project_token)
        if not token:
            raise ValueError("source_project_token is required")
        client = self.business_api_client
        if not bool(client.is_available()):
            raise RuntimeError(
                "Business API is unavailable; project mapping changes require an online cloud connection"
            )
        before = client.read_project_mapping(token)
        if before.not_modified or before.envelope is None:
            raise RuntimeError("Business API did not provide the current project mapping revision")
        payload = before.envelope.get("payload")
        mapping = payload.get("mapping") if isinstance(payload, dict) else None
        base_revision = int(mapping.get("revision") or 0) if isinstance(mapping, dict) else 0
        mutation_payload: dict[str, Any] = {}
        if operation == "bind":
            clean_project_id = str(project_id or "").strip()
            if not clean_project_id:
                raise ValueError("project_id is required to bind a project mapping")
            mutation_payload["project_id"] = clean_project_id
        committed = client.commit_mutation(
            {
                "operation": operation,
                "entity_type": "project_mapping",
                "entity_id": token,
                "base_revision": base_revision,
                "payload": mutation_payload,
                "client_mutation_id": uuid.uuid4().hex,
            }
        )
        authoritative = committed.get("authoritative") if isinstance(committed, dict) else None
        canonical = authoritative.get("mapping") if isinstance(authoritative, dict) else None
        if not isinstance(canonical, dict) or int(canonical.get("revision") or 0) <= base_revision:
            refreshed = client.read_project_mapping(token)
            refreshed_payload = refreshed.envelope.get("payload") if refreshed.envelope else None
            canonical = (
                refreshed_payload.get("mapping") if isinstance(refreshed_payload, dict) else None
            )
        if not isinstance(canonical, dict) or int(canonical.get("revision") or 0) <= base_revision:
            raise RuntimeError("Business API mutation did not return a refreshed project mapping")
        from .business_api_read_models import invalidate_all_read_model_caches

        invalidate_all_read_model_caches(self.db)

    def _upsert_mapping(
        self,
        source_project_token: str,
        project_id: str,
        *,
        state: str,
        method: str,
        confidence: float,
        user_id: str,
    ) -> None:
        token = _clean_token(source_project_token)
        now = str(time.time())
        flow_count, amount_total = _token_flow_stats(self.db, token)
        old_row = self.db.fetchone(
            """
            SELECT revision FROM cloud_project_mapping
            WHERE org_id=? AND source_project_token=?
            """,
            (self.org_id, token),
        )
        base_revision = None if old_row is None else int(old_row["revision"] or 0)
        # S2 集中写入闸(#50·服务层): 同一映射内容全等重写 → **跳 mirror 写 + 跳 sync enqueue**(去同步 churn)。
        # 本方法无独立审计(归属变更的审计由调用方记), 故 no-op 时整体早返。业务列 = project_id/mapping_state/
        # mapping_method/confidence/flow_count/split_amount_total/is_deleted(is_deleted=0 → 软删态因不等而复活;
        # 派生的 flow_count/split_amount_total 变 → 不等 → 照写, 新统计照传)。
        from costflow.services import mirror_write

        resulting = {
            "project_id": project_id,
            "mapping_state": state,
            "mapping_method": method,
            "confidence": confidence,
            "flow_count": flow_count,
            "split_amount_total": amount_total,
            "is_deleted": 0,
        }
        skip, chash = mirror_write.evaluate_upsert(
            self.db,
            "cloud_project_mapping",
            "org_id=? AND source_project_token=?",
            (self.org_id, token),
            resulting,
        )
        if skip:
            return
        self.db.execute(
            """
            INSERT INTO cloud_project_mapping(
                org_id, source_project_token, project_id, mapping_state,
                mapping_method, confidence, flow_count, split_amount_total,
                created_at, updated_at, is_deleted, deleted_at, content_hash
            ) VALUES(?,?,?,?,?,?,?,?,?,?,0,NULL,?)
            ON CONFLICT(org_id, source_project_token) DO UPDATE SET
                project_id=excluded.project_id,
                mapping_state=excluded.mapping_state,
                mapping_method=excluded.mapping_method,
                confidence=excluded.confidence,
                flow_count=excluded.flow_count,
                split_amount_total=excluded.split_amount_total,
                updated_at=excluded.updated_at,
                revision=revision + 1,
                is_deleted=0,
                deleted_at=NULL,
                content_hash=excluded.content_hash
            """,
            (
                self.org_id,
                token,
                project_id,
                state,
                method,
                confidence,
                flow_count,
                amount_total,
                now,
                now,
                chash,
            ),
        )
        self.sync_queue.enqueue(
            entity_type="project_mapping",
            entity_key=token,
            action="upsert",
            payload={
                "org_id": self.org_id,
                "source_project_token": token,
                "project_id": project_id,
                "mapping_state": state,
                "mapping_method": method,
                "confidence": confidence,
                "updated_by": user_id,
                CHANGE_ENVELOPE_PAYLOAD_KEY: self.business_edits.payload(
                    self.business_edits.mirror_update(
                        entity_type="project_mapping",
                        entity_key=token,
                        primary_key={"org_id": self.org_id, "source_project_token": token},
                        patch={
                            "project_id": project_id,
                            "mapping_state": state,
                            "mapping_method": method,
                            "confidence": confidence,
                        },
                        actor_user_id=user_id,
                        action="project_mapping.upsert",
                        base_revision=base_revision,
                        source_module=(
                            "costflow.services.project_views.ProjectMappingService._upsert_mapping"
                        ),
                    )
                ),
            },
        )

    def _affected_flow_rows(self, source_project_token: str) -> list[Mapping[str, Any]]:
        token = _clean_token(source_project_token)
        return [
            row
            for row in FlowTransactionDAO(self.db).all_rows()
            if token and token in _source_tokens_from_flow(row)
        ]


def fixed_columns_for_view(view_key: str) -> tuple[str, ...]:
    if view_key == VIEW_COST_SUMMARY:
        return COST_SUMMARY_FIXED_FIELDS
    if view_key == VIEW_PROJECT_INFO:
        return PROJECT_INFO_FIXED_FIELDS
    return ()


def project_info_values(project: Mapping[str, Any], profile: Mapping[str, Any]) -> dict[str, Any]:
    values = {
        "project_id": project.get("project_id") or "",
        "project_number": (
            project.get("project_number")
            if project.get("project_number") is not None
            else project.get("project_id") or ""
        ),
        "project_name": project.get("project_name") or "",
        "project_type": profile.get("project_type") or "",
        "project_cost_owner": profile.get("cost_owner") or "",
        "project_latest_progress": profile.get("latest_progress") or "",
        "area_type": _area_type_label(profile.get("area_type") or "building_area"),
        "house_type": profile.get("house_type") or "",
        "floor_count": _number_or_none(profile.get("floor_count")),
        "construction_type": profile.get("construction_type") or "",
        "zone": profile.get("zone") or "",
        "occupancy_group": profile.get("occupancy_group") or "",
        "plot_area": _to_float(profile.get("plot_area")),
        "main_living_area": _to_float(profile.get("main_living_area")),
        "main_floor_1_area": _to_float(profile.get("main_floor_1_area")),
        "main_floor_2_area": _to_float(profile.get("main_floor_2_area")),
        "main_floor_3_area": _to_float(profile.get("main_floor_3_area")),
        "main_garage_area": _to_float(profile.get("main_garage_area")),
        "main_porch_area": _to_float(profile.get("main_porch_area")),
        "main_balcony_deck_area": _to_float(profile.get("main_balcony_deck_area")),
        "main_exterior_wall_area": _to_float(profile.get("main_exterior_wall_area")),
        "main_roof_area": _to_float(profile.get("main_roof_area")),
        "adu_living_area": _to_float(profile.get("adu_living_area")),
        "adu_garage_area": _to_float(profile.get("adu_garage_area")),
        "adu_porch_area": _to_float(profile.get("adu_porch_area")),
        "adu_balcony_deck_area": _to_float(profile.get("adu_balcony_deck_area")),
        "adu_exterior_wall_area": _to_float(profile.get("adu_exterior_wall_area")),
        "adu_roof_area": _to_float(profile.get("adu_roof_area")),
        "show_in_cost_summary": _effective_show_in_cost_summary(profile),
    }
    values["main_building_area"] = values["main_living_area"] + values["main_garage_area"]
    values["adu_building_area"] = values["adu_living_area"] + values["adu_garage_area"]
    values["building_area"] = values["main_building_area"] + values["adu_building_area"]
    values["living_area"] = values["main_living_area"] + values["adu_living_area"]
    values["garage_area"] = values["main_garage_area"] + values["adu_garage_area"]
    values["porch_balcony_deck_area"] = (
        values["main_porch_area"]
        + values["main_balcony_deck_area"]
        + values["adu_porch_area"]
        + values["adu_balcony_deck_area"]
    )
    values["exterior_wall_area"] = (
        values["main_exterior_wall_area"] + values["adu_exterior_wall_area"]
    )
    values["roof_area"] = values["main_roof_area"] + values["adu_roof_area"]
    # owner 2026-06-07: 项目信息视角 = 可编辑的标准项目主数据表, 显示全部行(含子行),
    # 末列「是否为子行」标记该项目是否为子行(子行不参与识别/排列)。
    values["is_sub_row"] = "子行" if _project_is_sub_row(project) else ""
    return values


def _effective_show_in_cost_summary(profile: Mapping[str, Any]) -> str:
    text = str((profile or {}).get("show_in_cost_summary") or "").strip()
    if text in {"是", "否"}:
        return text
    folded = text.casefold()
    if folded in {"yes", "y", "true", "1"}:
        return "是"
    if folded in {"no", "n", "false", "0"}:
        return "否"
    return "是" if str((profile or {}).get("cost_owner") or "").strip() else "否"


def _normalize_area_type(value: Any) -> str:
    text = str(value or "").strip()
    if text in {"生活面积", "living", "living_area"}:
        return "living_area"
    if text in {"建筑面积", "总建筑面积", "building", "building_area", ""}:
        return "building_area"
    return text


def _area_type_label(value: Any) -> str:
    normalized = _normalize_area_type(value)
    if normalized == "living_area":
        return "生活面积"
    return "建筑面积"


def _project_is_sub_row(row: Mapping[str, Any]) -> bool:
    """项目是否为「子行」(不参与识别/排列): 显式 raw_json.parent_id 非空, 或按编号约定
    (Sxxxx-NN, NN≠00) 可派生出父项目。与 master_data_dialog 的子行标记同口径。"""
    import json

    from costflow.project_map import derive_parent_id

    try:
        raw = json.loads(row.get("raw_json") or "{}")
    except (TypeError, ValueError):
        raw = {}
    if isinstance(raw, dict) and "parent_id" in raw:
        return bool(str(raw.get("parent_id") or "").strip())
    number = row.get("project_number")
    if number is None:
        number = row.get("project_id")
    return bool(derive_parent_id(str(number or "")))


def _project_master_rows(
    db: Database, org_id: str, *, non_sub_row_only: bool = False
) -> list[Mapping[str, Any]]:
    """标准项目表行。``non_sub_row_only=True`` → 只返回非子行(顶层、参与识别)项目
    (owner 2026-06-07: 项目信息 / 成本汇总按标准项目表非子行排列)。"""
    rows = [
        {key: row[key] for key in row.keys()}
        for row in db.fetchall(
            """
            SELECT * FROM cloud_project_master
            WHERE org_id=? AND is_deleted=0
            ORDER BY COALESCE(project_number, project_id) ASC
            """,
            (org_id,),
        )
    ]
    if non_sub_row_only:
        rows = [r for r in rows if not _project_is_sub_row(r)]
    return rows


def _profile_by_project(db: Database, org_id: str) -> dict[str, Mapping[str, Any]]:
    return {
        str(row["project_id"]): {key: row[key] for key in row.keys()}
        for row in db.fetchall(
            """
            SELECT * FROM cloud_project_profile
            WHERE org_id=? AND is_deleted=0
            """,
            (org_id,),
        )
    }


def _budget_totals(db: Database, org_id: str) -> dict[str, float]:
    """每项目预算总额。★P1 财务单一口径(#5): 生产口径 = 项目预算工作簿**当前版本**的合计行金额
    (``cloud_project_budget_versions.budget_amount``, is_current=1)——必须与科目视角合计行的预算源
    (``analysis._v2_budget_grand_total`` → ``ProjectBudgetVersionDAO.current_for_project``)**同表同口径**,
    否则成本汇总/底部状态栏的「预算」恒 0(历史 bug: 误读了**生产恒空**的 ``cloud_budget_rows``,
    实测真实库该表 0 行、预算全在工作簿版本表)。没有工作簿版本的项目回退旧 ``cloud_budget_rows``
    (兼容历史/测试数据), 故两条路并存、生产走工作簿。"""
    out: dict[str, float] = {
        str(row["project_id"]): _to_float(row["budget_amount"])
        for row in db.fetchall(
            """
            SELECT project_id, budget_amount
            FROM cloud_project_budget_versions
            WHERE org_id=? AND is_current=1 AND COALESCE(is_deleted, 0)=0
            """,
            (org_id,),
        )
    }
    for row in db.fetchall(
        """
        SELECT project_id, SUM(COALESCE(budget_amount, 0)) AS amount
        FROM cloud_budget_rows
        WHERE org_id=? AND is_deleted=0
        GROUP BY project_id
        """,
        (org_id,),
    ):
        pid = str(row["project_id"])
        if pid not in out:  # 工作簿没有该项目版本时才回退旧表
            out[pid] = _to_float(row["amount"])
    return out


def _budget_ids(db: Database, org_id: str) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for row in db.fetchall(
        """
        SELECT id, project_id FROM cloud_budget_rows
        WHERE org_id=? AND is_deleted=0
        ORDER BY id ASC
        """,
        (org_id,),
    ):
        out.setdefault(str(row["project_id"]), []).append(str(row["id"]))
    return out


def _signed_contract_totals(db: Database, org_id: str) -> dict[str, float]:
    return {
        str(row["project_id"]): _to_float(row["amount"])
        for row in db.fetchall(
            """
            SELECT project_id, SUM(COALESCE(contract_amount, 0)) AS amount
            FROM cloud_contract_ledger
            WHERE org_id=? AND is_deleted=0 AND contract_status IN ('signed', 'closed')
            GROUP BY project_id
            """,
            (org_id,),
        )
    }


def _signed_contract_ids(db: Database, org_id: str) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for row in db.fetchall(
        """
        SELECT id, project_id FROM cloud_contract_ledger
        WHERE org_id=? AND is_deleted=0 AND contract_status IN ('signed', 'closed')
        ORDER BY id ASC
        """,
        (org_id,),
    ):
        out.setdefault(str(row["project_id"]), []).append(str(row["id"]))
    return out


def ui_analysis_overrides_by_project(db: Database) -> dict[str, dict[str, str]]:
    """Map project_id -> cost-summary cells stored in the legacy UI override settings."""
    try:
        from ..db import SettingsDAO

        raw = SettingsDAO(db).get("analysis_overrides")
        data = json.loads(raw) if raw else {}
    except Exception:
        return {}
    if not isinstance(data, dict):
        return {}
    by_project: dict[str, dict[str, str]] = {}
    for row_id, row_vals in data.items():
        if not isinstance(row_vals, dict):
            continue
        project_id = str(row_vals.get("summary_project_id") or "").strip()
        if not project_id:
            rid = str(row_id)
            if rid.startswith("summary-"):
                project_id = rid[len("summary-") :].strip()
        if not project_id:
            continue
        merged = by_project.setdefault(project_id, {})
        for key, value in row_vals.items():
            key_text = str(key)
            if key_text.startswith("summary_"):
                merged[key_text] = str(value or "")
    return by_project


def _cost_overrides(db: Database, org_id: str) -> dict[str, dict[str, Mapping[str, Any]]]:
    out: dict[str, dict[str, Mapping[str, Any]]] = {}
    for row in db.fetchall(
        """
        SELECT rowid AS id, * FROM cloud_project_cost_overrides
        WHERE org_id=?
        """,
        (org_id,),
    ):
        out.setdefault(str(row["project_id"]), {})[str(row["field_key"])] = {
            key: row[key] for key in row.keys()
        }
    return out


def _legacy_contract_row_ids(db: Database) -> set[str]:
    return {str(row["row_id"]) for row in db.fetchall("SELECT row_id FROM contract_rows")}


def _cost_summary_cache_key(
    filters: CostSummaryFilter, user_id: str, include_unconfirmed: bool
) -> str:
    return "|".join(
        [
            user_id,
            str(include_unconfirmed),
            ",".join(sorted(filters.cost_owners)),
            ",".join(sorted(filters.project_types)),
            ",".join(sorted(filters.project_ids)),
        ]
    )


def _record_ids_for_projects(db: Database, project_ids: frozenset[str]) -> set[int]:
    if not project_ids:
        return set()
    placeholders = ",".join("?" for _ in project_ids)
    rows = db.fetchall(
        f"""
        SELECT DISTINCT record_key FROM flow_transactions
        WHERE recognized_project_id IN ({placeholders}) AND record_key IS NOT NULL
        """,
        list(sorted(project_ids)),
    )
    out: set[int] = set()
    for row in rows:
        rid = record_id_for_key(str(row["record_key"] or ""))
        if rid > 0:
            out.add(rid)
    return out


def _leaf_split_assignments(
    db: Database,
    org_id: str,
    project_ids: set[str],
    *,
    record_ids: set[int] | None = None,
) -> list[LeafSplitAssignment]:
    if record_ids:
        placeholders = ",".join("?" for _ in record_ids)
        split_rows = db.fetchall(
            f"""
            SELECT * FROM split_rows
            WHERE record_id IN ({placeholders}) AND COALESCE(is_deleted,0)=0
            ORDER BY record_id ASC, sort_order ASC
            """,
            sorted(record_ids),
        )
    else:
        # 逐视图体检(Phase 5): 排除软删 tombstone(手动删除的拆分行), 与引擎 hydrate 同口径,
        # 否则成本汇总按项目的叶子金额会把已删拆分行算进去 → 项目动态成本虚高。
        split_rows = db.fetchall(
            "SELECT * FROM split_rows WHERE COALESCE(is_deleted,0)=0 "
            "ORDER BY record_id ASC, sort_order ASC"
        )
    parent_ids = {str(row["parent_row_id"]) for row in split_rows if row["parent_row_id"]}
    flow_by_record_id = _flow_rows_by_record_id(db)
    mappings = _project_mappings(db, org_id)
    projects_by_name = _projects_by_name(db, org_id)
    out: list[LeafSplitAssignment] = []
    for row in split_rows:
        row_id = str(row["row_id"])
        if row_id in parent_ids:
            continue
        flow = flow_by_record_id.get(int(row["record_id"] or 0), {})
        assignment = _assign_leaf_split(row, flow, mappings, project_ids, projects_by_name)
        out.append(assignment)
    out.extend(_flow_unconfirmed_without_split_rows(db, split_rows, project_ids))
    return out


class _BucketLeaf:
    """contract_incurred_amount 只读的轻量叶子(纯 DB 无引擎)。承诺口径(v18)按 recognized_cost_code
    分组实付, 故也带上该字段。"""

    __slots__ = ("row_id", "split_amount", "parent_row_id", "recognized_cost_code")

    def __init__(self, row_id: str, amount: float, recognized_cost_code: str = ""):
        self.row_id = row_id
        self.split_amount = amount
        self.parent_row_id = None
        self.recognized_cost_code = recognized_cost_code


def _commitment_incurred_by_project(
    db: Database,
    org_id: str,
    assignments_by_project: Mapping[str, list[LeafSplitAssignment]],
    *,
    per_code_out: "dict | None" = None,
) -> dict[str, float]:
    """承诺口径「已发生」(每项目) —— P1 财务单一口径(#5/#7)。

    ``per_code_out`` 非 None(owner 2026-06-26 560 报障 成本汇总待发生改 Σ二级): 顺手填**每(项目,码)
    承诺口径已发生** ``{pid: {code: incurred}}``——与 ``contract_incurred_amount`` 内部逐码口径完全一致
    (max(承诺,实付) 有承诺/实付净额 无承诺), 供成本汇总按二级算待发生。不传则只返每项目总额(零回归)。

    与**科目视角字面一致**的已发生: 复用 ``contract_matching.match_contracts`` +
    ``cost_rollup.contract_incurred_amount``(科目视角同两个纯函数), 绝不在此复制简化匹配(防双轨漂移)。
    承诺口径 = 每(合同,码) ``max(台账承诺额, Σ流程实付)`` + 无合同付款。叶子/合同/覆盖的构造照抄
    ``main_window._v2_compute_contract_match`` 的字段映射, 只是从 DB 取(无 SplitEngine)。

    ``assignments_by_project`` = 调用方(``_build_view_uncached``)已按「计入动态 + 已确认」过滤好的每项目
    取数叶子 → 整桶喂 contract_incurred_amount(无流程合成行不参与合同匹配, 落"无合同付款"=uncontracted,
    与科目视角一致)。返回 ``{project_id: 已发生}``。
    """
    from costflow.cost_rollup import contract_incurred_amount
    from costflow.db import ContractLedgerDAO, ContractRowOverrideDAO
    from costflow.services.contract_matching import LeafKey, LedgerContract, match_contracts
    from costflow.services.off_process_cost import is_off_process_key

    # 1) 合同匹配输入 = 全部取数叶子(level∈(0,3)、非他人 parent、未删、**非无流程合成行**), 与
    #    _v2_compute_contract_match 同口径(它从 engine.all_rows level∈(0,3) + 跳过 is_off_process)。
    rows = db.fetchall(
        "SELECT row_id, record_id, parent_row_id, level, sort_order, record_key, "
        "split_amount, cost_code, recognized_cost_code, recognized_project_name "
        "FROM split_rows WHERE COALESCE(is_deleted,0)=0 AND level IN (0,3) "
        "ORDER BY record_id ASC, sort_order ASC"
    )
    # v18 承诺口径: 实付按 recognized_cost_code(已对齐合同叶子)分组; 项目名取自叶子(与 ContractIndex
    # 键空间一致, 都是规范项目名)。
    code_by_rowid = {
        str(r["row_id"]): (str(r["recognized_cost_code"] or "") or str(r["cost_code"] or ""))
        for r in rows
    }
    name_by_rowid = {str(r["row_id"]): str(r["recognized_project_name"] or "") for r in rows}
    parent_ids = {str(r["parent_row_id"]) for r in rows if r["parent_row_id"]}
    flow_vd: dict[str, tuple[str, str]] = {}
    for f in db.fetchall(
        "SELECT record_key, payee, recognized_vendor_name, desc_details, desc_reason "
        "FROM flow_transactions"
    ):
        vendor = str(f["recognized_vendor_name"] or "") or str(f["payee"] or "")
        detail = " ".join(str(f[k] or "") for k in ("desc_details", "desc_reason"))
        flow_vd[str(f["record_key"] or "")] = (vendor, detail)
    leaves: list[LeafKey] = []
    for r in rows:
        rid = str(r["row_id"])
        rkey = str(r["record_key"] or "")
        if rid in parent_ids or is_off_process_key(rkey):
            continue
        vendor, detail = flow_vd.get(rkey, ("", ""))
        leaves.append(
            LeafKey(
                row_id=rid,
                code=str(r["recognized_cost_code"] or "") or str(r["cost_code"] or ""),
                project=str(r["recognized_project_name"] or ""),
                vendor=vendor,
                amount=_to_float(r["split_amount"]),
                detail=detail,
            )
        )
    # 2) 合同台账 + 人工归属覆盖。owner 2026-06-21: 台账装配 + 项目名归一(标准名)+ 去重(同一合同两种
    #    项目名拼写不翻倍)统一走 load_ledger_contracts(与承诺索引同口径; 修正此前"台账已是规范名"的
    #    错误假设 —— 旧导入识别不出时存了原文)。
    from costflow.services.contract_index import load_ledger_contracts

    contracts = load_ledger_contracts(db, org_id)
    overrides = ContractRowOverrideDAO(db).all_overrides(org_id)
    contracts_by_row = match_contracts(leaves, contracts, overrides).contracts_by_row

    # 2b) v18 合同口径(owner 2026-06-20): 建 ContractIndex 取每(项目,叶子码)**已签合同承诺额**。承诺
    #     口径已发生 = 每叶子码 max(承诺, 实付), 已签未付计全额(无流程合同也计, 如 Stucco)。失败回退旧口径。
    commitment_index = None
    try:
        from costflow.cost_code import load_cost_codes_from_db
        from costflow.master_data_sync import load_vendors_from_db
        from costflow.project_map import VendorResolver
        from costflow.services.contract_index import build_contract_index

        commitment_index = build_contract_index(
            db,
            org_id,
            load_cost_codes_from_db(db, org_id),
            VendorResolver(load_vendors_from_db(db, org_id)),  # plain, 与流程侧同款
        )
    except Exception as e:  # noqa: BLE001 — 索引失败回退旧逐(合同,码)口径(commitment_by_code=None)
        print(f"_commitment_incurred_by_project contract index warning: {e}")

    # 2c) 审计 A4(2026-06-21): 无流程成本(off-process)不在 split_rows(每次从 DAO 重建注入), 但科目/费用
    #     类别**逐码明细**经 _v2_inject_off_process 注入了它(仅 include_in_dynamic=是)→ 本函数(合计/底部
    #     状态栏走它经 _v2_canonical_incurred_by_project)若不加同样的 off-process, 则合计 < Σ明细。按(项目,码)
    #     注入与明细端**逐字一致**(同"是"过滤/同 project_id/同 cost_code/同 amount)。
    off_leaves_by_pid: dict[str, list[tuple[str, str, float]]] = {}
    off_name_by_pid: dict[str, str] = {}
    try:
        from costflow.db import OffProcessCostDAO
        from costflow.services.off_process_cost import (
            normalised_in_dynamic,
            record_key_for,
            to_amount,
        )

        for r in OffProcessCostDAO(db).list(org_id):
            if normalised_in_dynamic(r.get("include_in_dynamic")) != "是":
                continue
            opid = str(r.get("project_id") or "")
            off_leaves_by_pid.setdefault(opid, []).append(
                (
                    record_key_for(r.get("id")) + "-L0",  # 唯一 row_id(leaf_items 按 row_id 去重)
                    str(r.get("cost_code") or ""),
                    to_amount(r.get("amount")),
                )
            )
            if str(r.get("project_name") or ""):
                off_name_by_pid.setdefault(opid, str(r.get("project_name")))
    except Exception as e:  # noqa: BLE001 — off-process 取数失败不应中断合计(退化为不含 off-process, 同旧)
        print(f"_commitment_incurred_by_project off-process warning: {e}")

    # 3) 每项目把其(计入动态、已确认)叶子整桶喂 contract_incurred_amount → 承诺口径已发生。
    out: dict[str, float] = {}
    assign_by_pid = {str(pid): items for pid, items in assignments_by_project.items()}
    for pid in set(assign_by_pid) | set(off_leaves_by_pid):  # 含 off-process-only 项目
        items = assign_by_pid.get(pid, [])
        bucket = [
            (None, _BucketLeaf(it.row_id, it.amount, code_by_rowid.get(str(it.row_id), "")))
            for it in items
        ]
        for off_rowid, off_code, off_amt in off_leaves_by_pid.get(pid, []):
            bucket.append((None, _BucketLeaf(off_rowid, off_amt, off_code)))
        commit = None
        if commitment_index is not None:
            pname = next(
                (
                    name_by_rowid.get(str(it.row_id), "")
                    for it in items
                    if name_by_rowid.get(str(it.row_id), "")
                ),
                "",
            ) or off_name_by_pid.get(pid, "")  # off-process-only 项目用 off-process 行的项目名
            commit = commitment_index.commitment_for_project(pname) if pname else {}
        out[pid] = contract_incurred_amount(bucket, contracts_by_row, commitment_by_code=commit)
        if per_code_out is not None:
            # 逐(项目,码)已发生 —— 与 contract_incurred_amount 承诺模式内部口径逐字一致:
            # 有承诺码 max(承诺,实付), 无承诺码 实付净额(含退款负数, 不夹 0)。供成本汇总按二级算待发生。
            from costflow.cost_rollup import leaf_items as _leaf_items
            from costflow.cost_rollup import to_float as _to_f

            paid_by_code: dict = {}
            for _rec, _sr in _leaf_items(bucket):
                _c = str(
                    getattr(_sr, "recognized_cost_code", "") or getattr(_sr, "cost_code", "") or ""
                )
                paid_by_code[_c] = paid_by_code.get(_c, 0.0) + _to_f(
                    getattr(_sr, "split_amount", 0.0)
                )
            _commit = commit or {}
            pc: dict = {}
            for _c in set(paid_by_code) | set(_commit):
                _cm = _to_f(_commit.get(_c, 0.0))
                _pd = paid_by_code.get(_c, 0.0)
                pc[_c] = round(max(_cm, _pd) if _cm > 0 else _pd, 2)
            per_code_out[pid] = pc
    return out


def _budget_own_by_project_code(db: Database, org_id: str, cost_codes) -> dict:
    """每(项目,科目码)的 own 预算 ``{pid: {code: own_budget}}`` —— 与科目视角逐码预算同口径
    (复用 presenter._code_budget_own 的三态去重)。owner 2026-06-26 (560 报障): 成本汇总待发生改
    Σ二级需逐码预算。服务层从项目预算工作簿版本 blob 解析(与控制器 _v2_load_project_budgets_by_code
    **同算法的服务层副本** —— 避免改控制器/多窗口冲突; 两处口径须一致, test_cost_summary 守卫)。失败静默 {}。"""
    import json as _json
    from collections import defaultdict

    rows_by_pid_code: dict = defaultdict(lambda: defaultdict(list))
    try:
        from costflow.db import ProjectBudgetVersionDAO
        from costflow.services.cost_code_utils import normalise_cost_code
        from costflow.services.project_budget_workbook import field_index_map

        def _cell(values, f2i, r, field):
            i = f2i.get(field)
            if i is None or not (0 <= r < len(values)):
                return ""
            row = values[r]
            return row[i] if 0 <= i < len(row) else ""

        pids = [
            str(row["project_id"])
            for row in db.fetchall(
                "SELECT DISTINCT project_id FROM cloud_project_budget_versions "
                "WHERE org_id=? AND is_current=1 AND COALESCE(is_deleted,0)=0",
                (org_id,),
            )
        ]
        current_by_pid = ProjectBudgetVersionDAO(db).current_for_projects("local", pids)
        for pid in pids:
            ver = current_by_pid.get(pid)
            if ver is None or int(ver["is_deleted"] or 0):
                continue
            try:
                grid = _json.loads(ver["snapshot_json"] or "{}")
                recognized = _json.loads(ver["recognized_json"] or "{}")
                label_map = _json.loads(ver["column_label_map_json"] or "{}")
            except (ValueError, TypeError):
                continue
            values = (grid or {}).get("values") or []
            f2i = field_index_map(label_map)
            summary_manual = False
            summary_idx = -1
            try:
                summary_manual = bool(ver["summary_row_manual"])
                summary_idx = int(ver["summary_row_index"])
            except (KeyError, IndexError, TypeError, ValueError):
                pass
            cur_bare = None
            cur_rolled = False
            for r_str, rec in sorted(
                (recognized or {}).items(),
                key=lambda kv: int(kv[0]) if str(kv[0]).lstrip("-").isdigit() else 0,
            ):
                try:
                    r = int(r_str)
                except (ValueError, TypeError):
                    continue
                if summary_manual and 0 <= summary_idx < r:
                    continue
                combined = str((rec or {}).get("cost_code") or "")
                if not combined:
                    continue
                bare = combined
                if cost_codes is not None:
                    ent = cost_codes.get(combined)
                    bare = ent.code if ent is not None else combined
                raw_cc = str(_cell(values, f2i, r, "cost_code") or "").strip()
                if raw_cc:
                    ex_tok = raw_cc.split()[0] if raw_cc.split() else ""
                    ex = normalise_cost_code(ex_tok)
                    cur_bare = bare
                    cur_rolled = bool(ex) and ex != bare
                    is_rolled = cur_rolled
                else:
                    is_rolled = cur_rolled if cur_bare == bare else False
                rows_by_pid_code[pid][bare].append(
                    {
                        "item": str(_cell(values, f2i, r, "item") or ""),
                        "quantity": _cell(values, f2i, r, "quantity"),
                        "budget": _cell(values, f2i, r, "budget"),
                        "is_breakdown": not bool(raw_cc),
                        "is_rolled": is_rolled,
                    }
                )
    except Exception as e:  # noqa: BLE001 — 取数失败退化为无逐码预算(待发生回退总额口径), 不崩
        print(f"_budget_own_by_project_code warning: {e}")
        return {}
    from costflow.views.presenter import _code_budget_own

    out: dict = {}
    for pid, code_rows in rows_by_pid_code.items():
        out[pid] = {code: _code_budget_own(rows) for code, rows in code_rows.items()}
    return out


def _proj_level_three(own_inc: dict, own_bud: dict):
    """单项目 Σ二级 ``(待发生, 超支, 结余)`` —— 与科目视角 ``three_cols_by_level`` 完全同口径
    (二级算·一级汇总·三级空; own 预算经 budget_leaf 去重后卷)。own_inc/own_bud = 该项目每码 own
    已发生/预算。空项目返 (None,None,None)。"""
    from costflow.cost_rollup import (
        budget_leaf_codes,
        code_level,
        hierarchy_rollup,
        sum_three_cols,
        three_cols_by_level,
    )

    # 无逐码预算(测试/旧数据/该项目无工作簿版本) → 返 None, 调用方回退项目总额口径(max(0,预算−已发生));
    # 否则按二级算会把待发生强行算成 0(忽略了 _budget_totals 的合计行预算)。
    if not any(_to_float(v) for v in (own_bud or {}).values()):
        return None
    all_codes = set(own_inc or {}) | set(own_bud or {})
    leaves = budget_leaf_codes(own_bud or {})
    ri = hierarchy_rollup(
        {c: {"i": _to_float((own_inc or {}).get(c, 0.0))} for c in all_codes},
        target_codes=all_codes,
    )
    rb = hierarchy_rollup(
        {
            c: {"b": (_to_float((own_bud or {}).get(c, 0.0)) if c in leaves else 0.0)}
            for c in all_codes
        },
        target_codes=all_codes,
    )
    rinc = {c: ri.get(c, {}).get("i", 0.0) for c in ri}
    rbud = {c: rb.get(c, {}).get("b", 0.0) for c in rb}
    three = three_cols_by_level(rinc, rbud, target_codes=set(rinc) | set(rbud))
    return sum_three_cols([three[c][:3] for c in three if code_level(c) == 2])


def _row_str(row: Mapping[str, Any], key: str) -> str:
    """读 sqlite Row / dict 的列, 列缺失或空 → 空串。"""
    try:
        return str(row[key] or "").strip()
    except (KeyError, IndexError, TypeError):
        return ""


def _assign_leaf_split(
    split_row: Mapping[str, Any],
    flow: Mapping[str, Any],
    mappings: Mapping[str, Mapping[str, Any]],
    project_ids: set[str],
    projects_by_name: Mapping[str, str],
) -> LeafSplitAssignment:
    split_token = _clean_token(split_row["project_name"])
    source_tokens = [split_token, *_source_tokens_from_flow(flow)]
    source_tokens = [token for token in dict.fromkeys(source_tokens) if token]
    record_key = str(flow.get("record_key") or split_row["record_id"])
    amount = _to_float(split_row["split_amount"])

    # owner 2026-06-08: 成本汇总优先用「叶子自身」存的识别(与流程视角/项目筛选同源),
    # 多项目流程的每条叶子各自归到正确项目(否则按 flow 级单一识别会把整条流程分错桶 → 某项目=0)。
    # 叶子无识别(旧数据/测试 fixture)才回退到下面的 mapping/flow 级逻辑。
    leaf_rid = _row_str(split_row, "recognized_project_id")
    leaf_state = _row_str(split_row, "recognized_project_state")
    leaf_name = _row_str(split_row, "recognized_project_name")
    leaf_method = _row_str(split_row, "recognized_project_method") or "leaf"
    if leaf_rid:
        if leaf_state in CONFIRMED_PROJECT_STATES and leaf_rid in project_ids:
            return LeafSplitAssignment(
                str(split_row["row_id"]),
                int(split_row["record_id"] or 0),
                record_key,
                amount,
                leaf_rid,
                leaf_name or split_token,
                leaf_state,
                leaf_method,
            )
        # 有 id 但未确认 / 不在主数据 → 未确认桶, 按叶子识别名字面去重。
        return _unconfirmed_assignment(
            split_row,
            record_key,
            amount,
            [leaf_name or split_token],
            leaf_state or "unmatched",
            leaf_method,
        )
    if leaf_name:
        # 无 id 但有识别名(无法对应类) → 按该识别名字面值各成桶。
        return _unconfirmed_assignment(
            split_row,
            record_key,
            amount,
            [leaf_name],
            leaf_state or "unmatched",
            leaf_method,
        )

    for token in source_tokens:
        mapped = mappings.get(token.casefold())
        if not mapped:
            continue
        mapped_project_id = str(mapped.get("project_id") or "")
        if not mapped_project_id:
            return LeafSplitAssignment(
                str(split_row["row_id"]),
                int(split_row["record_id"] or 0),
                record_key,
                amount,
                "",
                token,
                str(mapped.get("mapping_state") or "unmatched"),
                str(mapped.get("mapping_method") or "manual"),
                "token mapped without project",
            )
        if mapped_project_id not in project_ids:
            return LeafSplitAssignment(
                str(split_row["row_id"]),
                int(split_row["record_id"] or 0),
                record_key,
                amount,
                "",
                token,
                str(mapped.get("mapping_state") or "manual_override"),
                str(mapped.get("mapping_method") or "manual"),
                "mapped project missing from master",
            )
        return LeafSplitAssignment(
            str(split_row["row_id"]),
            int(split_row["record_id"] or 0),
            record_key,
            amount,
            mapped_project_id,
            token,
            str(mapped.get("mapping_state") or "manual_override"),
            str(mapped.get("mapping_method") or "manual"),
        )

    recognized_project_id = str(flow.get("recognized_project_id") or "")
    recognized_state = str(flow.get("recognized_project_state") or "")
    recognized_method = str(flow.get("recognized_project_method") or "")
    if recognized_project_id:
        if recognized_state not in CONFIRMED_PROJECT_STATES:
            return _unconfirmed_assignment(
                split_row, record_key, amount, source_tokens, recognized_state, recognized_method
            )
        if recognized_project_id not in project_ids:
            return _unconfirmed_assignment(
                split_row,
                record_key,
                amount,
                source_tokens,
                recognized_state,
                recognized_method,
                "recognized project missing from master",
            )
        return LeafSplitAssignment(
            str(split_row["row_id"]),
            int(split_row["record_id"] or 0),
            record_key,
            amount,
            recognized_project_id,
            source_tokens[0] if source_tokens else "",
            recognized_state,
            recognized_method,
        )

    if split_token in project_ids:
        return LeafSplitAssignment(
            str(split_row["row_id"]),
            int(split_row["record_id"] or 0),
            record_key,
            amount,
            split_token,
            split_token,
            "confirmed",
            "split_project_id",
        )
    project_id_by_name = projects_by_name.get(split_token.casefold())
    if project_id_by_name:
        return LeafSplitAssignment(
            str(split_row["row_id"]),
            int(split_row["record_id"] or 0),
            record_key,
            amount,
            project_id_by_name,
            split_token,
            "confirmed",
            "split_project_name",
        )
    state = recognized_state or ("blank" if not source_tokens else "unmatched")
    return _unconfirmed_assignment(
        split_row, record_key, amount, source_tokens, state, recognized_method
    )


def _unconfirmed_assignment(
    split_row: Mapping[str, Any],
    record_key: str,
    amount: float,
    source_tokens: list[str],
    state: str,
    method: str,
    warning: str = "",
) -> LeafSplitAssignment:
    return LeafSplitAssignment(
        str(split_row["row_id"]),
        int(split_row["record_id"] or 0),
        record_key,
        amount,
        "",
        source_tokens[0] if source_tokens else "",
        state or "unmatched",
        method or "",
        warning,
    )


def _flow_rows_by_record_id(db: Database) -> dict[int, Mapping[str, Any]]:
    out: dict[int, Mapping[str, Any]] = {}
    for row in FlowTransactionDAO(db).all_rows():
        rid = record_id_for_key(str(row.get("record_key") or ""))
        if rid and rid not in out:
            out[rid] = row
    return out


def _project_mappings(db: Database, org_id: str) -> dict[str, Mapping[str, Any]]:
    return {
        str(row["source_project_token"]).casefold(): {key: row[key] for key in row.keys()}
        for row in db.fetchall(
            """
            SELECT * FROM cloud_project_mapping
            WHERE org_id=? AND is_deleted=0
            """,
            (org_id,),
        )
    }


def _projects_by_name(db: Database, org_id: str) -> dict[str, str]:
    return {
        str(row["project_name"] or "").casefold(): str(row["project_id"])
        for row in db.fetchall(
            """
            SELECT project_id, project_name FROM cloud_project_master
            WHERE org_id=? AND is_deleted=0
            """,
            (org_id,),
        )
        if str(row["project_name"] or "").strip()
    }


def _flow_unconfirmed_without_split_rows(
    db: Database, split_rows: Iterable[Mapping[str, Any]], project_ids: set[str]
) -> list[LeafSplitAssignment]:
    record_ids_with_splits = {int(row["record_id"] or 0) for row in split_rows}
    out = []
    for row in FlowTransactionDAO(db).all_rows():
        record_id = record_id_for_key(str(row.get("record_key") or ""))
        if record_id in record_ids_with_splits:
            continue
        state = str(row.get("recognized_project_state") or "")
        recognized_project_id = str(row.get("recognized_project_id") or "")
        if (
            recognized_project_id
            and recognized_project_id in project_ids
            and state in CONFIRMED_PROJECT_STATES
        ):
            continue
        if (
            state in {"", "confirmed", "suggested", "manual_override"}
            and recognized_project_id in project_ids
        ):
            continue
        tokens = _source_tokens_from_flow(row)
        out.append(
            LeafSplitAssignment(
                row_id=f"flow:{row.get('record_key')}",
                record_id=record_id,
                record_key=str(row.get("record_key") or ""),
                amount=0.0,
                project_id="",
                source_token=tokens[0] if tokens else "",
                state=state or ("blank" if not tokens else "unmatched"),
                method=str(row.get("recognized_project_method") or ""),
            )
        )
    return out


def _source_tokens_from_flow(row: Mapping[str, Any]) -> list[str]:
    values = [
        row.get("source_project_token"),
        row.get("source_project_text"),
        row.get("sw_project_addr"),
        row.get("desc_project_addr"),
        row.get("desc_project"),
    ]
    tokens: list[str] = []
    for value in values:
        for token in split_multi_token(str(value or "")):
            cleaned = _clean_token(token)
            if cleaned:
                tokens.append(cleaned)
    return list(dict.fromkeys(tokens))


def _token_flow_stats(db: Database, token: str) -> tuple[int, float]:
    affected_records = {
        row["record_key"]
        for row in FlowTransactionDAO(db).all_rows()
        if token and token in _source_tokens_from_flow(row)
    }
    total = 0.0
    for assignment in _leaf_split_assignments(db, LOCAL_ORG_ID, set()):
        if assignment.source_token == token:
            total += assignment.amount
    return len(affected_records), round(total, 2)


def _project_info_lineage(values: Mapping[str, Any]) -> dict[str, FormulaLineage]:
    formulas = {
        "main_building_area": "main_living_area + main_garage_area",
        "adu_building_area": "adu_living_area + adu_garage_area",
        "building_area": "main_building_area + adu_building_area",
        "living_area": "main_living_area + adu_living_area",
        "garage_area": "main_garage_area + adu_garage_area",
        "porch_balcony_deck_area": "main_porch_area + main_balcony_deck_area + adu_porch_area + adu_balcony_deck_area",
        "exterior_wall_area": "main_exterior_wall_area",
        "roof_area": "main_roof_area",
    }
    return {
        key: FormulaLineage(
            key,
            key,
            formula,
            values.get(key),
            {
                part: values.get(part)
                for part in formula.replace("+", " ").split()
                if part.endswith("_area")
            },
        )
        for key, formula in formulas.items()
    }


def _metric_or_none(amount: float, area: float) -> float | None:
    result = compute_area_metric(amount, area)
    return None if result.value is None else result.value


def _summary_field_with_ui_override(
    ui_row_overrides: Mapping[str, str],
    summary_key: str,
    profile_value: Any,
) -> str:
    if summary_key in ui_row_overrides:
        return str(ui_row_overrides[summary_key] or "")
    return str(profile_value or "")


def _to_float(value: Any) -> float:
    # 去 $/, + 会计负数括号(owner 金额带 $, 原版只去 "," 致解析成 0; item8 同源)。
    s = str(value if value is not None else "").strip().replace(",", "").replace("$", "")
    if not s:
        return 0.0
    neg = s.startswith("(") and s.endswith(")")
    s = s.strip("()")
    try:
        f = float(s)
    except (TypeError, ValueError):
        return 0.0
    return -f if neg else f


def _number_or_none(value: Any) -> float | None:
    if value in (None, ""):
        return None
    return _to_float(value)


def _to_int(value: Any) -> int:
    try:
        return int(str(value or "0").strip() or 0)
    except (TypeError, ValueError):
        return 0


def _clean_token(value: Any) -> str:
    return str(value or "").strip()


def _stringify(value: Any) -> str:
    return "" if value is None else str(value)

"""Unified analysis presenters for the UI redesign.

The existing Qt grid presenter remains in place.  This service provides the
Phase 8 data/presenter layer with shared project assignment, vendor mapping,
scope-cost-code handling and Phase 4/6 formula results.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from ..cost_code import CostCodeEntry, CostCodeIndex
from ..cost_logic import FEE_MATERIAL, FEE_OTHER, FEE_SUBCONTRACTOR, classify_fee_category
from ..db import Database
from ..master_data_sync import LOCAL_ORG_ID
from .project_views import (
    CostSummaryPresenter,
    _flow_rows_by_record_id,
    _leaf_split_assignments,
    _to_float,
)

VIEW_FLOW = "flow"
VIEW_COST_CODE = "cost_code"
VIEW_CONTRACT_PLANNING = "contract_planning"
VIEW_SUPPLIER = "supplier"
VIEW_FEE_CATEGORY = "fee_category"
VIEW_COST_METRICS = "cost_metrics"

FLOW_GROUP_COST_OWNER = "cost_owner"
FLOW_GROUP_PROJECT_TYPE = "project_type"
FLOW_GROUP_PROJECT_ID = "project_id"
FLOW_GROUP_FLOW_COST_CODE = "flow_cost_code"
FLOW_GROUP_TIME = "time"


@dataclass(frozen=True)
class AnalysisRow:
    row_key: str
    section: str
    group_key: str
    values: Mapping[str, Any]
    children: tuple[AnalysisRow, ...] = ()


@dataclass(frozen=True)
class AnalysisView:
    view_key: str
    rows: tuple[AnalysisRow, ...]
    warnings: tuple[str, ...] = ()
    metadata: Mapping[str, Any] = field(default_factory=dict)


class UnifiedAnalysisPresenter:
    """Build Phase 8 analysis views from the local SQLite cache."""

    def __init__(self, db: Database, cost_codes: CostCodeIndex, *, org_id: str = LOCAL_ORG_ID):
        self.db = db
        self.cost_codes = cost_codes
        self.org_id = org_id

    def _cached_view(self, key: str, builder) -> AnalysisView:
        from .cache_coordinator import CacheCoordinator, CacheKey

        return CacheCoordinator(self.db).get(CacheKey("analysis", key), builder)

    def build_flow_view(self, *, group_by: str = FLOW_GROUP_PROJECT_ID) -> AnalysisView:
        return self._cached_view(
            f"flow:{group_by}",
            lambda: self._build_flow_view_uncached(group_by=group_by),
        )

    def _build_flow_view_uncached(self, *, group_by: str = FLOW_GROUP_PROJECT_ID) -> AnalysisView:
        rows = sorted(self._detail_rows(), key=lambda row: self._flow_sort_key(row, group_by))
        grouped: dict[str, list[AnalysisRow]] = {}
        for row in rows:
            grouped.setdefault(str(row.values.get(group_by) or ""), []).append(row)
        group_rows = [
            AnalysisRow(
                row_key=f"group:{group_by}:{group_key}",
                section="group",
                group_key=group_key,
                values={
                    "group_by": group_by,
                    "group_key": group_key,
                    "flow_count": len(children),
                    "split_amount": round(
                        sum(_to_float(child.values.get("split_amount")) for child in children), 2
                    ),
                },
                children=tuple(children),
            )
            for group_key, children in grouped.items()
        ]
        return AnalysisView(VIEW_FLOW, tuple(group_rows), metadata={"group_by": group_by})

    def build_cost_code_view(self) -> AnalysisView:
        return self._cached_view("cost_code", self._build_cost_code_view_uncached)

    def _build_cost_code_view_uncached(self) -> AnalysisView:
        detail_rows = self._detail_rows()
        grouped: dict[str, list[AnalysisRow]] = {}
        unmatched: list[AnalysisRow] = []
        for row in detail_rows:
            scope_code = str(row.values.get("scope_cost_code") or "")
            if not scope_code:
                unmatched.append(row)
            else:
                grouped.setdefault(scope_code, []).append(row)
        rows: list[AnalysisRow] = []
        for scope_code in sorted(grouped):
            children = grouped[scope_code]
            rows.append(
                AnalysisRow(
                    row_key=f"scope:{scope_code}",
                    section="confirmed",
                    group_key=scope_code,
                    values={
                        "scope_cost_code": scope_code,
                        "flow_count": len(children),
                        "split_amount": round(
                            sum(_to_float(child.values.get("split_amount")) for child in children),
                            2,
                        ),
                        "flow_cost_codes": " | ".join(
                            dict.fromkeys(
                                str(child.values.get("flow_cost_code") or "") for child in children
                            )
                        ),
                    },
                    children=tuple(children),
                )
            )
        if unmatched:
            rows.append(
                AnalysisRow(
                    row_key="scope:__unmatched__",
                    section="unmatched_scope",
                    group_key="__unmatched__",
                    values={
                        "scope_cost_code": "",
                        "flow_count": len(unmatched),
                        "split_amount": round(
                            sum(_to_float(child.values.get("split_amount")) for child in unmatched),
                            2,
                        ),
                    },
                    children=tuple(unmatched),
                )
            )
        return AnalysisView(VIEW_COST_CODE, tuple(rows))

    def build_contract_planning_view(self) -> AnalysisView:
        return self._cached_view("contract", self._build_contract_planning_view_uncached)

    def _build_contract_planning_view_uncached(self) -> AnalysisView:
        detail_rows = self._detail_rows()
        contract_rows = _contract_rows_by_split(self.db)
        grouped: dict[str, list[AnalysisRow]] = {}
        for row in detail_rows:
            contract = contract_rows.get(str(row.values.get("split_row_id") or ""))
            key = (
                str(contract.get("contract_id") or "__uncontracted__")
                if contract
                else "__uncontracted__"
            )
            values = dict(row.values)
            if contract:
                values.update(
                    {
                        "contract_plan_no": contract.get("planned_no") or "",
                        "contract_plan_name": contract.get("planned_name") or "",
                        "contract_planned_amount": _to_float(contract.get("planned_amount")),
                        "contract_name": contract.get("name") or "",
                        "contract_amount_or_uncontracted_payment": _to_float(
                            contract.get("amount_override")
                        ),
                    }
                )
            else:
                values.update(
                    {
                        "contract_plan_no": "",
                        "contract_plan_name": "",
                        "contract_planned_amount": 0.0,
                        "contract_name": "",
                        "contract_amount_or_uncontracted_payment": _to_float(
                            row.values.get("split_amount")
                        ),
                    }
                )
            values["paid_amount"] = _to_float(row.values.get("split_amount"))
            values["remaining_unpaid_amount"] = round(
                values["contract_amount_or_uncontracted_payment"] - values["paid_amount"], 2
            )
            grouped.setdefault(key, []).append(
                AnalysisRow(
                    row_key=f"contract_detail:{row.row_key}",
                    section="detail",
                    group_key=key,
                    values=values,
                )
            )
        out = []
        for key, children in grouped.items():
            out.append(
                AnalysisRow(
                    row_key=f"contract:{key}",
                    section="uncontracted" if key == "__uncontracted__" else "confirmed",
                    group_key=key,
                    values={
                        "contract_id": "" if key == "__uncontracted__" else key,
                        "paid_amount": round(
                            sum(_to_float(child.values.get("paid_amount")) for child in children), 2
                        ),
                        "contract_amount_or_uncontracted_payment": round(
                            sum(
                                _to_float(
                                    child.values.get("contract_amount_or_uncontracted_payment")
                                )
                                for child in children
                            ),
                            2,
                        ),
                        "remaining_unpaid_amount": round(
                            sum(
                                _to_float(child.values.get("remaining_unpaid_amount"))
                                for child in children
                            ),
                            2,
                        ),
                    },
                    children=tuple(children),
                )
            )
        return AnalysisView(VIEW_CONTRACT_PLANNING, tuple(out))

    def build_supplier_view(self) -> AnalysisView:
        return self._cached_view("supplier", self._build_supplier_view_uncached)

    def _build_supplier_view_uncached(self) -> AnalysisView:
        grouped: dict[str, list[AnalysisRow]] = {}
        for row in self._detail_rows():
            key = str(
                row.values.get("vendor_id") or row.values.get("vendor_name") or "__unconfirmed__"
            )
            grouped.setdefault(key, []).append(row)
        rows = []
        for key, children in grouped.items():
            rows.append(
                AnalysisRow(
                    row_key=f"supplier:{key}",
                    section="unconfirmed" if key == "__unconfirmed__" else "confirmed",
                    group_key=key,
                    values={
                        "vendor_id": "" if key == "__unconfirmed__" else key,
                        "vendor_name": children[0].values.get("vendor_name") or "",
                        "flow_count": len(children),
                        "split_amount": round(
                            sum(_to_float(child.values.get("split_amount")) for child in children),
                            2,
                        ),
                    },
                    children=tuple(children),
                )
            )
        return AnalysisView(VIEW_SUPPLIER, tuple(rows))

    def build_fee_category_view(self) -> AnalysisView:
        return self._cached_view("fee_category", self._build_fee_category_view_uncached)

    def _build_fee_category_view_uncached(self) -> AnalysisView:
        contract_row_ids = set(_contract_rows_by_split(self.db))
        grouped: dict[str, list[AnalysisRow]] = {}
        for row in self._detail_rows():
            scope_code = str(row.values.get("scope_cost_code") or "")
            entry = self.cost_codes.get(scope_code)
            if str(row.values.get("split_row_id") or "") in contract_row_ids:
                category = FEE_SUBCONTRACTOR
            elif entry:
                category = classify_fee_category(scope_code, entry.description)
            else:
                category = FEE_OTHER
            grouped.setdefault(category, []).append(row)
        rows = []
        for category in (FEE_MATERIAL, "人工费", FEE_SUBCONTRACTOR, FEE_OTHER):
            children = grouped.get(category, [])
            if not children:
                continue
            rows.append(
                AnalysisRow(
                    row_key=f"fee:{category}",
                    section="confirmed",
                    group_key=category,
                    values={
                        "fee_category": category,
                        "flow_count": len(children),
                        "split_amount": round(
                            sum(_to_float(child.values.get("split_amount")) for child in children),
                            2,
                        ),
                    },
                    children=tuple(children),
                )
            )
        return AnalysisView(VIEW_FEE_CATEGORY, tuple(rows))

    def build_cost_metrics_view(self) -> AnalysisView:
        return self._cached_view("metrics", self._build_cost_metrics_view_uncached)

    def _build_cost_metrics_view_uncached(self) -> AnalysisView:
        summary = CostSummaryPresenter(self.db, org_id=self.org_id).build_view()
        rows = []
        for row in summary.confirmed_rows:
            values = dict(row.values)
            rows.append(
                AnalysisRow(
                    row_key=f"metrics:{row.row_key}",
                    section="confirmed",
                    group_key=str(values.get("summary_project_id") or ""),
                    values={
                        "project_id": values.get("summary_project_id"),
                        "project_name": values.get("summary_project_name"),
                        "area": values.get("summary_area"),
                        "budget_amount": values.get("summary_budget_amount"),
                        "dynamic_cost": values.get("summary_dynamic_cost"),
                        "budget_unit_metric": values.get("summary_budget_unit_metric"),
                        "dynamic_unit_metric": values.get("summary_dynamic_unit_metric"),
                    },
                    children=(),
                )
            )
        return AnalysisView(VIEW_COST_METRICS, tuple(rows))

    def _detail_rows(self) -> list[AnalysisRow]:
        flow_by_record = _flow_rows_by_record_id(self.db)
        project_ids = _project_ids(self.db, self.org_id)
        assignments = _leaf_split_assignments(self.db, self.org_id, project_ids)
        profiles = _profiles(self.db, self.org_id)
        vendor_mappings = _vendor_mappings(self.db, self.org_id)
        rows = []
        for assignment in assignments:
            if not assignment.is_confirmed:
                continue
            flow = flow_by_record.get(assignment.record_id, {})
            profile = profiles.get(assignment.project_id, {})
            flow_cost_code = _flow_cost_code_for_split(self.db, assignment.row_id, flow)
            scope_entry = self._scope_entry(flow_cost_code)
            vendor_id, vendor_name = _vendor_for_flow(flow, vendor_mappings)
            values = {
                "split_row_id": assignment.row_id,
                "record_key": assignment.record_key,
                "project_id": assignment.project_id,
                "project_type": profile.get("project_type") or "",
                "cost_owner": profile.get("cost_owner") or "",
                "flow_cost_code": flow_cost_code,
                "scope_cost_code": scope_entry.code if scope_entry else "",
                "request_no": flow.get("request_no") or "",
                "flow_type": flow.get("flow_type") or "",
                "flow_status": flow.get("status") or "",
                "flow_amount": _to_float(flow.get("amount")),
                "split_amount": assignment.amount,
                "flow_reason": flow.get("desc_reason") or "",
                "flow_details": flow.get("desc_details") or "",
                "vendor_id": vendor_id,
                "vendor_name": vendor_name,
                "time_key": _time_key(flow.get("request_no")),
            }
            rows.append(
                AnalysisRow(
                    row_key=f"detail:{assignment.row_id}",
                    section="detail",
                    group_key=assignment.project_id,
                    values=values,
                )
            )
        return rows

    def _scope_entry(self, flow_cost_code: str) -> CostCodeEntry | None:
        if not flow_cost_code:
            return None
        for token in str(flow_cost_code).split("|"):
            entry = self.cost_codes.get(token.strip())
            if entry:
                return entry
        return None

    @staticmethod
    def _flow_sort_key(row: AnalysisRow, group_by: str) -> tuple[Any, ...]:
        if group_by == FLOW_GROUP_TIME:
            return (row.values.get("time_key") or "", row.values.get("record_key") or "")
        return (row.values.get(group_by) or "", row.values.get("record_key") or "")


def _flow_cost_code_for_split(db: Database, row_id: str, flow: Mapping[str, Any]) -> str:
    row = db.fetchone("SELECT cost_code FROM split_rows WHERE row_id=?", (row_id,))
    split_code = str(row["cost_code"] or "") if row else ""
    return split_code or str(flow.get("sw_cost_code") or flow.get("desc_cost_code") or "")


def _project_ids(db: Database, org_id: str) -> set[str]:
    return {
        str(row["project_id"])
        for row in db.fetchall(
            "SELECT project_id FROM cloud_project_master WHERE org_id=? AND is_deleted=0",
            (org_id,),
        )
    }


def _profiles(db: Database, org_id: str) -> dict[str, Mapping[str, Any]]:
    return {
        str(row["project_id"]): {key: row[key] for key in row.keys()}
        for row in db.fetchall(
            "SELECT * FROM cloud_project_profile WHERE org_id=? AND is_deleted=0",
            (org_id,),
        )
    }


def _vendor_mappings(db: Database, org_id: str) -> dict[str, tuple[str, str]]:
    return {
        str(row["raw_vendor_name"] or "").casefold(): (
            str(row["vendor_id"] or ""),
            str(row["vendor_name"] or ""),
        )
        for row in db.fetchall(
            """
            SELECT raw_vendor_name, vendor_id, vendor_name FROM cloud_vendor_mapping
            WHERE org_id=? AND is_deleted=0
            """,
            (org_id,),
        )
    }


def _vendor_for_flow(
    flow: Mapping[str, Any],
    vendor_mappings: Mapping[str, tuple[str, str]],
) -> tuple[str, str]:
    payee = str(flow.get("payee") or "")
    mapped = vendor_mappings.get(payee.casefold())
    if mapped:
        return mapped
    return str(flow.get("recognized_vendor_id") or ""), str(
        flow.get("recognized_vendor_name") or ""
    )


def _contract_rows_by_split(db: Database) -> dict[str, Mapping[str, Any]]:
    out = {}
    for row in db.fetchall(
        """
        SELECT cr.row_id, c.* FROM contract_rows cr
        JOIN contracts c ON c.contract_id = cr.contract_id
        """
    ):
        out[str(row["row_id"])] = {key: row[key] for key in row.keys()}
    return out


def _time_key(request_no: Any) -> str:
    text = str(request_no or "")
    match = re.search(r"(\d{4})[-/](\d{1,2})[-/](\d{1,2})", text)
    if match:
        year, month, day = match.groups()
        return f"{int(year):04d}-{int(month):02d}-{int(day):02d}"
    return text

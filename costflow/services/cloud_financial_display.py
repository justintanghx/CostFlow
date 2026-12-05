"""Pure binding from one verified cloud snapshot to every financial surface."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import ROUND_HALF_EVEN, ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any

from costflow.services.grid_filter_sort import CostCodeFilterScope

_MISSING_CELL = object()

FINANCIAL_CONTRACT_SCHEMA = "financial_contract.v1"
FINANCIAL_CONTRACT_CURRENCY = "USD"

_PRIMARY_DETAIL_AMOUNT = {
    "flow": "split_amount",
    "cost_code": "split_amount",
    "supplier": "split_amount",
    "fee_category": "fee_incurred_dynamic_cost",
    "cost_summary": "summary_dynamic_cost",
    "contract_ledger": "led_contract_amount",
    "off_process_cost": "op_amount",
}

_PROJECT_METRIC_FOOTER_FIELDS = {
    "cost_code": {
        "bg_amount": "budget_amount",
        "subject_dynamic_cost": "dynamic_cost",
        "subject_incurred_dynamic_cost": "incurred_cost",
        "subject_unincurred_dynamic_cost": "pending_cost",
        "subject_budget_overrun": "budget_overrun",
        "subject_budget_surplus": "budget_surplus",
    },
    "fee_category": {
        "fee_budget_amount": "budget_amount",
        "fee_incurred_dynamic_cost": "incurred_cost",
    },
}


class CloudFinancialDisplayError(ValueError):
    """Raised when a cloud financial display cannot be bound safely."""


@dataclass(frozen=True)
class CloudFinancialDisplay:
    """One immutable result reused by footer, status, cards and export."""

    view_key: str
    scope_key: str
    snapshot_revision: str
    contract_revision: str
    contract_hash: str
    project_count: int
    project_metrics: dict[str, float]
    footer_cells: dict[str, str]
    footer_raw_cells: dict[str, float | None]
    visible_detail_count: int
    detail_amount_key: str
    detail_amount_total: float
    summary_text: str
    scope_flow_count: int | None
    fixed_summary_text: str
    budget_warnings: tuple[dict[str, Any], ...] = ()
    contract_count: int = 0
    contract_line_count: int = 0
    financial_available: bool = True


def build_cloud_financial_display(
    *,
    rows: Sequence[Any],
    columns: Sequence[Any],
    view_key: str,
    scope_key: str,
    snapshot_revision: str,
    financial_contract: Mapping[str, Any] | None,
    authoritative_footer: Mapping[str, Any] | None = None,
    contract_row_counts: tuple[int, int] | None = None,
    expected_query_hash: str = "",
    expected_total_count: int | None = None,
    expected_result_content_hash: str = "",
    language: str = "en",
    footer_scope: CostCodeFilterScope | None = None,
    scope_status_summary: Mapping[str, Any] | None = None,
) -> CloudFinancialDisplay:
    """Validate the server contract and bind one complete authoritative total.

    ``authoritative_footer`` is required by paged FLOW callers.  A caller may
    omit it only when ``rows`` is itself the complete verified working set.
    """
    flow_only_status = None
    if financial_contract is None and (
        view_key in {"flow", "project_info", "cost_summary"}
        or _mapping(scope_status_summary).get("view_key") == view_key
    ):
        from .scope_status_summary import ScopeStatusSummaryError, validate_flow_only_status_summary

        try:
            flow_only_status = validate_flow_only_status_summary(scope_status_summary,
                view_key="" if view_key in {"flow", "project_info", "cost_summary"} else view_key,
                scope_key=scope_key, flow_revision=(snapshot_revision if view_key == "flow" else
                    _mapping(scope_status_summary).get("flow_projection_revision")))
        except ScopeStatusSummaryError as exc:
            raise CloudFinancialDisplayError("FLOW financial availability identity is invalid") from exc
        contract = {"revision": "", "content_hash": ""}
    else:
        contract = _validated_contract(financial_contract, scope_key=scope_key)
    amount_keys = [
        str(getattr(column, "key", "") or "")
        for column in columns
        if bool(getattr(column, "is_amount", False))
        and not bool(getattr(column, "is_percent", False))
        and not bool(getattr(column, "no_footer_sum", False))
    ]
    bound_footer = (
        _validated_authoritative_footer(
            authoritative_footer,
            snapshot_revision=snapshot_revision,
            query_hash=expected_query_hash,
            total_count=expected_total_count,
            result_content_hash=expected_result_content_hash,
        )
        if authoritative_footer is not None
        else None
    )
    eligible = []
    detail_count = contract_count = contract_line_count = 0
    packed = None
    if bound_footer is None and view_key == "flow" and len(rows) >= 512:
        from .flow_ready_grid import ReadyGridRow

        if type(rows[0]) is ReadyGridRow:
            packed = rows[0].ready.financial_columns(rows, amount_keys)
    if packed is not None:
        kind, columns_by_key = packed
        eligible = rows
        detail_count = len(rows)
        contract_count = detail_count if kind == "contract" else 0
        contract_line_count = detail_count if kind == "line" else 0
    elif bound_footer is not None and view_key == "flow" and contract_row_counts is not None:
        contract_count, contract_line_count = contract_row_counts
    else:
        for row in rows:
            kind = _row_kind(row)
            contract_count += kind == "contract"
            contract_line_count += kind == "line"
            if (bound_footer is None and str(getattr(row, "row_id", "") or "") != "__totals__"
                    and not _row_is_deleted(row)):
                eligible.append(row)
                detail_count += not bool(getattr(row, "is_group", False))
    if bound_footer is None:
        totals = {
            key: _sum_authoritative_column(eligible, key=key, view_key=view_key, rows_are_eligible=True,
                                           packed_column=columns_by_key[key] if packed is not None else None)
            for key in amount_keys
            if key
        }
    else:
        values = _mapping(bound_footer.get("values"))
        totals = {key: _decimal(values.get(key)) for key in amount_keys if key in values}
        detail_count = int(bound_footer.get("total_count") or 0)
    metrics = {
        str(key): _float(_decimal(value))
        for key, value in _mapping(contract.get("metrics")).items()
    }
    project_count = int(contract.get("project_count") or 0)
    status_contract = flow_only_status or (
        _validated_scope_status_summary(
            scope_status_summary,
            scope_key=scope_key,
            financial_contract=contract,
            expected_flow_revision=(
                str(snapshot_revision or "").strip()
                if str(view_key or "").strip() in {"flow", "flow_projection"}
                else ""
            ),
        )
        if scope_status_summary is not None
        else None
    )
    scope_flow_count = (
        int(status_contract["flow_count"]) if status_contract is not None else None
    )
    fixed_summary = (
        cloud_fixed_scope_summary_text(
            flow_count=scope_flow_count,
            budget=float(metrics.get("budget_amount", 0.0)),
            dynamic=float(metrics.get("dynamic_cost", 0.0)),
            language=language,
            financial_available=flow_only_status is None,
        )
        if scope_flow_count is not None
        else ""
    )
    if view_key == "cost_summary":
        visible_projects = {}
        for row in rows:
            if _row_is_deleted(row) or bool(getattr(row, "is_group", False)) or _row_identity(row) == "__totals__":
                continue
            raw = getattr(row, "raw_cells", {}) or {}
            project_id = str(raw.get("summary_project_id") or raw.get("project_id") or _row_identity(row))
            if project_id:
                visible_projects.setdefault(project_id, row)
        project_count = len(visible_projects)
        for metric, column in {
            "budget_amount": "summary_budget_amount", "dynamic_cost": "summary_dynamic_cost",
            "incurred_cost": "summary_incurred_cost", "pending_cost": "summary_pending_cost",
            "remaining_unpaid": "summary_remaining_payment", "budget_overrun": "summary_budget_overrun",
            "budget_surplus": "summary_budget_surplus",
        }.items():
            total = sum((_decimal(_raw_value(row, column)) for row in visible_projects.values()), Decimal())
            metrics[metric] = _float(total)
            if column in amount_keys:
                totals[column] = total
    cost_code_scope = footer_scope if view_key == "cost_code" else None
    if cost_code_scope is not None and cost_code_scope.kind == "flow_subset":
        totals = {
            key: totals.get(key, Decimal())
            for key in ("flow_amount", "split_amount")
            if key in amount_keys
        }
    elif cost_code_scope is not None and cost_code_scope.kind == "cost_code_subset":
        row_by_id = {
            str(getattr(row, "row_id", "") or ""): row
            for row in rows
            if str(getattr(row, "row_id", "") or "")
        }
        scoped_totals = {
            key: totals.get(key, Decimal())
            for key in ("flow_amount", "split_amount")
            if key in amount_keys
        }
        for key in ("bg_amount", "subject_contract_amount"):
            if key not in amount_keys:
                continue
            scoped_totals[key] = sum(
                (
                    _decimal(_footer_own(row_by_id[row_id]).get(key))
                    for row_id in cost_code_scope.owner_row_ids
                    if row_id in row_by_id and key in _footer_own(row_by_id[row_id])
                ),
                Decimal(),
            ).quantize(Decimal("0.01"))
        if cost_code_scope.all_roots_l1:
            for key in (
                "subject_unincurred_dynamic_cost",
                "subject_budget_overrun",
                "subject_budget_surplus",
            ):
                if key not in amount_keys:
                    continue
                scoped_totals[key] = sum(
                    (
                        _decimal(_footer_own(row_by_id[row_id]).get(key))
                        for row_id in cost_code_scope.selected_root_ids
                        if row_id in row_by_id and key in _footer_own(row_by_id[row_id])
                    ),
                    Decimal(),
                ).quantize(Decimal("0.01"))
        totals = scoped_totals
    # Financial summary cells in unfiltered Cost Code/Fee Category footers describe
    # the selected project scope, not a second sum of hierarchical presenter
    # rows.  Parent/child ownership and uncategorized amounts can make that
    # row-derived sum diverge from the one persisted financial contract.  Bind
    # these six user-facing totals to the same project authority used by cards,
    # widgets and Cost Summary; detail ``split_amount`` remains row-derived.
    if cost_code_scope is None or cost_code_scope.kind == "project":
        for footer_key, metric_key in _PROJECT_METRIC_FOOTER_FIELDS.get(
            str(view_key or ""), {}
        ).items():
            if footer_key in amount_keys and metric_key in metrics:
                totals[footer_key] = _decimal(metrics[metric_key])
    footer_cells = {key: _format_amount(value) for key, value in totals.items()}
    footer_raw = {key: _float(value) for key, value in totals.items()}
    if view_key == "cost_summary_detail":
        from costflow.services.cost_summary_detail import summary_detail_totals

        detail_totals = summary_detail_totals(
            getattr(row, "raw_cells", {}) or {} for row in rows
            if _row_identity(row) != "__totals__" and not _row_is_deleted(row)
        )
        for column in columns:
            key = str(getattr(column, "key", ""))
            if key not in detail_totals:
                continue
            value = detail_totals[key]
            footer_raw[key] = value
            footer_cells[key] = (
                "—" if value is None else f"{value * 100:.2f}%"
                if key == "csd_rate" else _format_amount(_decimal(value))
            )
    primary_key = _PRIMARY_DETAIL_AMOUNT.get(str(view_key or ""), "")
    if primary_key not in totals:
        primary_key = next(iter(totals), "")
    detail_total = _float(totals.get(primary_key, Decimal()))
    revision = str(snapshot_revision or "").strip()
    summary = cloud_financial_summary_text(
        view_key=view_key,
        detail_count=detail_count,
        amount=detail_total,
        contract_count=contract_count,
        contract_line_count=contract_line_count,
        language=language,
    )
    return CloudFinancialDisplay(
        view_key=str(view_key or ""),
        scope_key=str(scope_key or ""),
        snapshot_revision=revision,
        contract_revision=str(contract["revision"]),
        contract_hash=str(contract["content_hash"]),
        project_count=project_count,
        project_metrics=metrics,
        footer_cells=footer_cells,
        footer_raw_cells=footer_raw,
        visible_detail_count=detail_count,
        detail_amount_key=primary_key,
        detail_amount_total=detail_total,
        summary_text=summary,
        scope_flow_count=scope_flow_count,
        fixed_summary_text=fixed_summary,
        financial_available=flow_only_status is None,
        budget_warnings=tuple(
            dict(item)
            for item in contract.get("warnings") or ()
            if isinstance(item, Mapping)
            and str(item.get("code") or "") == "budget.declared_total_mismatch"
        ),
        contract_count=contract_count,
        contract_line_count=contract_line_count,
    )


def cloud_fixed_scope_summary_text(
    *,
    flow_count: int,
    budget: float,
    dynamic: float,
    language: str = "en",
    financial_available: bool = True,
) -> str:
    """Format the filter-invariant status for one verified scope revision."""

    from costflow.services.i18n import t_for_language

    if not financial_available:
        return t_for_language("status.flow_financial_unavailable", language).format(flows=flow_count)
    return t_for_language("status.fixed_scope_summary", language).format(
        flows=flow_count,
        budget=budget,
        dynamic=dynamic,
    )


def cloud_financial_summary_text(
    *,
    view_key: str,
    detail_count: int,
    amount: float,
    contract_count: int = 0,
    contract_line_count: int = 0,
    language: str = "en",
) -> str:
    """Describe the authoritative row hierarchy without flattening its meaning."""
    from costflow.services.i18n import t_for_language

    if view_key == "contract_ledger" and (contract_count or contract_line_count):
        return t_for_language("status.authoritative_contract_summary", language).format(
            contracts=contract_count,
            lines=contract_line_count,
            amount=amount,
        )
    return t_for_language("status.authoritative_financial_summary", language).format(
        count=detail_count,
        amount=amount,
    )


def _validated_authoritative_footer(
    footer: Mapping[str, Any],
    *,
    snapshot_revision: str,
    query_hash: str,
    total_count: int | None,
    result_content_hash: str,
) -> dict[str, Any]:
    bound = dict(footer)
    identity = {
        "schema_version": bound.get("schema_version"),
        "projection_revision": bound.get("projection_revision"),
        "scope_hash": bound.get("scope_hash"),
        "query_hash": bound.get("query_hash"),
        "total_count": bound.get("total_count"),
        "result_content_hash": bound.get("result_content_hash"),
        "values": bound.get("values"),
    }
    values = identity["values"]
    bucket_rows = identity["schema_version"] == "flow_footer.bucket.v1"
    if bucket_rows:
        from .flow_bucket_hash import ROW_SCHEMA, TEMPLATE_ROWS_SCHEMA

        identity["row_content_hash_schema"] = bound.get("row_content_hash_schema")
        if identity["row_content_hash_schema"] not in {ROW_SCHEMA, TEMPLATE_ROWS_SCHEMA}:
            raise CloudFinancialDisplayError("authoritative FLOW row checksum schema is invalid")
    if (
        identity["schema_version"] not in {"flow_footer.v1", "flow_footer.bucket.v1"}
        or str(identity["projection_revision"] or "") != str(snapshot_revision or "")
        or not str(identity["scope_hash"] or "")
        or str(identity["query_hash"] or "") != str(query_hash or "")
        or total_count is None
        or int(identity["total_count"] or 0) != int(total_count)
        or str(identity["result_content_hash"] or "")
        != str(result_content_hash or "")
        or not isinstance(values, Mapping)
        or set(values) != {"flow_amount", "split_amount"}
        or str(bound.get("content_hash") or "") != _canonical_hash(identity)
    ):
        raise CloudFinancialDisplayError("authoritative FLOW footer identity is invalid")
    return bound


def validate_cloud_composite_financial_metrics(
    display: CloudFinancialDisplay,
    widget_payload: Mapping[str, Any],
) -> None:
    """Reject composite same-name totals that diverge from the contract.

    Metrics matrices and cost-report history do not expose one current project
    total with an unambiguous mapping, so this check deliberately covers only
    the exact Payment and Project Budget totals their widgets publish.
    """
    if not isinstance(widget_payload, Mapping):
        raise CloudFinancialDisplayError("cloud composite widget payload is missing")
    if display.project_count != 1:
        return
    metrics = display.project_metrics
    if display.view_key == "payment":
        checks = {
            "budget_amount": _sum_mapping_values(widget_payload.get("budget_total_by_project")),
            "incurred_cost": _sum_mapping_values(widget_payload.get("incurred_total_by_project")),
        }
    elif display.view_key == "project_budget":
        summary = _mapping(widget_payload.get("summary"))
        checks = {"budget_amount": _decimal(summary.get("budget_amount"))}
    else:
        return
    for metric, actual in checks.items():
        expected = _decimal(metrics.get(metric))
        if actual.quantize(Decimal("0.01")) != expected.quantize(Decimal("0.01")):
            raise CloudFinancialDisplayError(
                f"{display.view_key} {metric} diverges from financial contract"
            )


def _validated_contract(
    contract: Mapping[str, Any],
    *,
    scope_key: str,
) -> dict[str, Any]:
    if not isinstance(contract, Mapping):
        raise CloudFinancialDisplayError("financial contract is missing")
    bound = dict(contract)
    identity = {
        "schema_version": bound.get("schema_version"),
        "currency": bound.get("currency"),
        "scope": bound.get("scope"),
        "project_count": bound.get("project_count"),
        "project_revisions": bound.get("project_revisions"),
        "metrics": bound.get("metrics"),
    }
    expected_revision = f"financial:{_canonical_hash(identity['project_revisions'])[:24]}"
    expected_hash = _canonical_hash(identity)
    contract_scope = _mapping(identity["scope"])
    if (
        identity["schema_version"] != FINANCIAL_CONTRACT_SCHEMA
        or identity["currency"] != FINANCIAL_CONTRACT_CURRENCY
        or str(contract_scope.get("scope_key") or "").strip() != str(scope_key or "").strip()
        or str(bound.get("revision") or "") != expected_revision
        or str(bound.get("content_hash") or "") != expected_hash
        or not isinstance(identity["metrics"], Mapping)
    ):
        raise CloudFinancialDisplayError("financial contract identity is invalid")
    return bound


def _validated_scope_status_summary(
    summary: Mapping[str, Any],
    *,
    scope_key: str,
    financial_contract: Mapping[str, Any],
    expected_flow_revision: str = "",
) -> dict[str, Any]:
    """Validate the fixed status identity without importing the server package."""

    if not isinstance(summary, Mapping):
        raise CloudFinancialDisplayError("scope status summary is missing")
    bound = dict(summary)
    scope = _mapping(bound.get("scope"))
    clean_scope_key = str(scope.get("scope_key") or "").strip()
    project_ids = [
        str(value or "").strip()
        for value in scope.get("authorized_project_ids") or ()
        if str(value or "").strip()
    ]
    canonical_project_ids = sorted(set(project_ids))
    flow_revision = str(bound.get("flow_projection_revision") or "").strip()
    financial_revision = str(bound.get("financial_contract_revision") or "").strip()
    financial_hash = str(bound.get("financial_contract_content_hash") or "").strip()
    flow_count = bound.get("flow_count")
    if isinstance(flow_count, bool):
        raise CloudFinancialDisplayError("scope status summary identity is invalid")
    try:
        clean_flow_count = int(flow_count)
    except (TypeError, ValueError) as exc:
        raise CloudFinancialDisplayError(
            "scope status summary identity is invalid"
        ) from exc
    identity = {
        "schema_version": bound.get("schema_version"),
        "scope": {
            "scope_key": clean_scope_key,
            "authorized_project_ids": canonical_project_ids,
        },
        "flow_projection_revision": flow_revision,
        "financial_contract_revision": financial_revision,
        "financial_contract_content_hash": financial_hash,
        "flow_count": clean_flow_count,
    }
    project_scope_valid = (
        clean_scope_key == "__org__"
        or canonical_project_ids == [clean_scope_key]
    )
    if (
        identity["schema_version"] != "scope_status_summary.v1"
        or clean_scope_key != str(scope_key or "").strip()
        or project_ids != canonical_project_ids
        or not project_scope_valid
        or not flow_revision
        or flow_revision == "0"
        or (
            bool(str(expected_flow_revision or "").strip())
            and flow_revision != str(expected_flow_revision or "").strip()
        )
        or financial_revision != str(financial_contract.get("revision") or "")
        or financial_hash != str(financial_contract.get("content_hash") or "")
        or len(financial_hash) != 64
        or clean_flow_count < 0
        or str(flow_count).strip() != str(clean_flow_count)
        or bound.get("scope") != identity["scope"]
        or str(bound.get("content_hash") or "") != _canonical_hash(identity)
    ):
        raise CloudFinancialDisplayError("scope status summary identity is invalid")
    return bound


def _sum_authoritative_column(
    rows: Sequence[Any],
    *,
    key: str,
    view_key: str,
    rows_are_eligible: bool = False,
    packed_column=None,
) -> Decimal:
    eligible = rows if rows_are_eligible else [
        row
        for row in rows
        if str(getattr(row, "row_id", "") or "") != "__totals__" and not _row_is_deleted(row)
    ]
    authoritative_own = ([] if packed_column is not None else
                         [own[key] for row in eligible if key in (own := _footer_own(row))])
    if authoritative_own:
        return sum(
            (_decimal(value) for value in authoritative_own),
            Decimal(),
        ).quantize(Decimal("0.01"))

    values = {}
    candidates = []
    if packed_column is not None:
        pool, positions = packed_column
        decimals = {}
        for row in eligible:
            slot = positions[row.position]
            if type(slot) is not int or not 2 <= slot < len(pool) + 2:
                raise CloudFinancialDisplayError("invalid FLOW financial column position")
            if slot not in decimals:
                raw = pool[slot - 2]
                decimals[slot] = None if raw is None or isinstance(raw, str) and not raw.strip() else _decimal(raw)
            value = decimals[slot]
            if value is not None:
                values[id(row)] = value
                candidates.append(row)
    else:
        for row in eligible:
            raw = _raw_value(row, key)
            if raw is None or (isinstance(raw, str) and not raw.strip()):
                continue
            values[id(row)] = _decimal(raw)
            candidates.append(row)
    if not candidates:
        return Decimal()

    if key == "split_amount":
        split_identity = (
            _cost_code_source_row_identity if view_key == "cost_code" else _row_identity
        )
        parent_ids = _split_parent_ids(
            candidates,
            identity=split_identity,
        )
        candidates = [
            row
            for row in candidates
            if not bool(getattr(row, "is_group", False)) and split_identity(row) not in parent_ids
        ]
        if view_key == "cost_code":
            candidates = _unique_rows(
                candidates,
                identity=_cost_code_source_row_identity,
            )
    elif key == "flow_amount":
        candidates = [row for row in candidates if not bool(getattr(row, "is_group", False))]
        unique = {}
        for row in candidates:
            identity = _flow_identity(row)
            if not all(identity):
                raise CloudFinancialDisplayError(
                    "flow amount source_key/record_key identity is missing"
                )
            unique.setdefault(identity, row)
        candidates = unique.values()
    elif key.startswith(("subject_", "bg_", "fee_")):
        group_rows = [row for row in candidates if bool(getattr(row, "is_group", False))]
        candidates = group_rows or [
            row for row in candidates if not bool(getattr(row, "is_group", False))
        ]
    else:
        detail_rows = [row for row in candidates if not bool(getattr(row, "is_group", False))]
        candidates = detail_rows or candidates

    total = Decimal()
    seen_visual_groups: set[tuple[str, str]] = set()
    for row in candidates:
        merge_identity = "" if packed_column is not None else _merge_identity(row, key)
        if merge_identity:
            marker = (key, merge_identity)
            if marker in seen_visual_groups:
                continue
            seen_visual_groups.add(marker)
        value = values[id(row)]
        if view_key == "flow" and key in {"flow_amount", "split_amount"}:
            # Match server cents per unique flow / eligible leaf split.
            rounding = ROUND_HALF_UP if key == "flow_amount" else ROUND_HALF_EVEN
            value = value.quantize(Decimal("0.01"), rounding=rounding)
        total += value
    return total.quantize(Decimal("0.01"))


def _split_parent_ids(rows: Sequence[Any], *, identity=None) -> set[str]:
    identity = identity or _row_identity
    row_ids = {identity(row) for row in rows}
    parents: set[str] = set()
    for row in rows:
        row_id = identity(row)
        record_id = int(getattr(row, "record_id", -1) or -1)
        if record_id >= 0 and int(getattr(row, "level", 0) or 0) > 1:
            possible = f"{record_id}-L1"
            if possible in row_ids:
                parents.add(possible)
        match = re.match(r"^(\d+)-L3-(\d+)-\d+$", row_id)
        if match:
            possible = f"{match.group(1)}-L2-{match.group(2)}"
            if possible in row_ids:
                parents.add(possible)
    return parents


def _unique_rows(rows: Sequence[Any], *, identity) -> list[Any]:
    result = []
    seen = set()
    for row in rows:
        marker = identity(row)
        if marker in seen or marker in {-1, None, ""}:
            continue
        seen.add(marker)
        result.append(row)
    return result


def _merge_identity(row: Any, key: str) -> str:
    shared = getattr(row, "shared_columns", ()) or ()
    if key in shared:
        return str(getattr(row, "merge_group", "") or "")
    return str((getattr(row, "span_overrides", {}) or {}).get(key) or "")


def _footer_own(row: Any) -> Mapping[str, Any]:
    own = getattr(row, "footer_own", None)
    if isinstance(own, Mapping):
        return own
    raw = _raw_cells(row)
    own = raw.get("__footer_own")
    return dict(own) if isinstance(own, Mapping) else {}


def _flow_identity(row: Any) -> tuple[str, str]:
    source = getattr(row, "source_key", "")
    record = getattr(row, "record_key", "")
    if not source or not record:
        raw = _raw_cells(row)
        source = source or raw.get("source_key")
        record = record or raw.get("record_key")
    return str(source or "").strip(), str(record or "").strip()


def _row_identity(row: Any) -> str:
    return str(getattr(row, "row_id", "") or "").strip()


def _row_kind(row: Any) -> str:
    raw = _raw_cells(row)
    return str(raw.get("row_kind") or "").strip().casefold()


def _cost_code_source_row_identity(row: Any) -> str:
    raw = _raw_cells(row)
    return str(
        getattr(row, "source_row_id", "") or raw.get("row_id") or getattr(row, "row_id", "") or ""
    ).strip()




def _raw_value(row: Any, key: str) -> Any:
    raw = _raw_cells(row)
    value = raw.get(key, _MISSING_CELL)
    if value is not _MISSING_CELL:
        return value
    return (getattr(row, "cells", {}) or {}).get(key)


def _row_is_deleted(row: Any) -> bool:
    value = _raw_cells(row).get("is_deleted", False)
    if isinstance(value, str):
        return value.strip().casefold() in {"1", "true", "yes"}
    return bool(value)


def _raw_cells(row: Any):
    # Empty mappings already implement get/contains correctly. In particular,
    # don't count every immutable column overlay just to read one field.
    raw = getattr(row, "raw_cells", None)
    return {} if raw is None else raw


def _decimal(value: Any) -> Decimal:
    if isinstance(value, str):
        value = value.replace(",", "").replace("$", "").strip()
    try:
        return Decimal(str(value or "0"))
    except (InvalidOperation, ValueError, TypeError) as exc:
        raise CloudFinancialDisplayError(f"invalid financial amount {value!r}") from exc


def _float(value: Decimal) -> float:
    return float(value.quantize(Decimal("0.01")))


def _format_amount(value: Decimal) -> str:
    return f"{_float(value):,.2f}"


def _mapping(value: Any) -> dict[str, Any]:
    return dict(value) if isinstance(value, Mapping) else {}


def _sum_mapping_values(value: Any) -> Decimal:
    return sum(
        (_decimal(item) for item in _mapping(value).values()),
        Decimal(),
    )


def _canonical_hash(value: Any) -> str:
    encoded = json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()

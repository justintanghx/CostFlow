"""Authoritative payloads for the four non-grid desktop widgets.

The generic analysis rows remain useful for export and diagnostics, but they
cannot reconstruct the payment timeline or the three metrics tables.  These
builders aggregate the same persisted PostgreSQL authority into stable,
JSON-only widget contracts.  The desktop only renders these structures.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping, Sequence
from datetime import date, datetime, timedelta
from typing import Any

from costflow.constants import UNCATEGORIZED_COST_CODE_BUCKET_ID

QueryRunner = Callable[[str, tuple[Any, ...]], Sequence[Mapping[str, Any]]]

GRANULARITIES = ("month", "week", "half_month", "quarter")


def payment_widget_payload(
    fetchall: QueryRunner,
    *,
    org_id: str,
    project_ids: tuple[str, ...],
) -> dict[str, Any]:
    projects = tuple(sorted({_text(value) for value in project_ids if _text(value)}))
    dictionaries = _cost_code_dictionary(fetchall, org_id=org_id)
    names = _project_names(fetchall, org_id=org_id, project_ids=projects)
    amounts, budget_totals, incurred = _p1_financial_amounts(
        fetchall,
        org_id=org_id,
        project_ids=projects,
        dictionaries=dictionaries,
    )
    if amounts is None:
        amounts, budget_totals = _budget_amounts(
            fetchall,
            org_id=org_id,
            project_ids=projects,
            dictionaries=dictionaries,
        )
        incurred = {
            _text(row.get("project_id")): _float(row.get("incurred_total"))
            for row in fetchall(
                """select project_id,
                          max(coalesce(nullif(values->>'summary_incurred_cost','')::numeric,0))
                            as incurred_total
                   from business_project_rollup_rows
                   where org_id=%s and project_id=any(%s::text[])
                   group by project_id""",
                (org_id, list(projects)),
            )
        }
    events = _dynamic_events(fetchall, org_id=org_id, project_ids=projects)
    semantic_timelines = _timelines_by_granularity(events)
    legacy_timelines = {
        granularity: {
            project_id: _legacy_payment_timeline(timeline, granularity=granularity)
            for project_id, timeline in timelines.items()
        }
        for granularity, timelines in semantic_timelines.items()
    }

    def selected_shape(timelines):
        return (
            timelines.get(projects[0], _empty_timeline(projects[0]))
            if len(projects) == 1
            else timelines
        )

    timelines_by_granularity = {
        granularity: (
            selected_shape(timelines)
        )
        for granularity, timelines in legacy_timelines.items()
    }
    legacy_amounts = _legacy_payment_amounts(amounts)
    return {
        "schema_version": "payment_widget.v1",
        "semantic_contract_version": "system_identity.v1",
        "granularity": "month",
        "timelines": timelines_by_granularity["month"],
        "timelines_by_granularity": timelines_by_granularity,
        "desc_by_code": {code: value["desc"] for code, value in dictionaries.items()},
        "project_names": names,
        "amounts_by_project": legacy_amounts,
        "amount_cost_code_keys_by_project": _payment_amount_code_keys(amounts),
        "combined_by_code": {code: value["combined"] for code, value in dictionaries.items()},
        "all_codes": list(dictionaries),
        "budget_total_by_project": budget_totals,
        "incurred_total_by_project": {
            project_id: incurred.get(project_id, 0.0) for project_id in projects
        },
    }


def metrics_widget_payload(
    fetchall: QueryRunner,
    *,
    org_id: str,
    project_ids: tuple[str, ...],
    project_info: Mapping[str, Any],
) -> dict[str, Any]:
    metric_overrides = _metric_overrides(fetchall, org_id=org_id)
    payment = payment_widget_payload(fetchall, org_id=org_id, project_ids=project_ids)
    amounts = payment["amounts_by_project"]
    names = payment["project_names"]
    dictionaries = {
        code: {
            "desc": payment["desc_by_code"].get(code, ""),
            "combined": payment["combined_by_code"].get(code, code),
            "level": _code_level(code),
        }
        for code in payment["all_codes"]
    }
    profiles = {
        _text((row.get("values") or {}).get("project_id")): dict(row.get("values") or {})
        for row in project_info.get("rows") or []
        if _text((row.get("values") or {}).get("project_id"))
    }
    projects = [
        project_id for project_id in project_ids if project_id in names or project_id in profiles
    ]
    project_meta = {
        project_id: {
            "project_type": _text(profiles.get(project_id, {}).get("project_type")),
            "cost_owner": _text(profiles.get(project_id, {}).get("project_cost_owner")),
        }
        for project_id in projects
    }
    building = _metrics_matrix(
        kind="building",
        projects=projects,
        names=names,
        profiles=profiles,
        amounts=amounts,
        dictionaries=dictionaries,
        project_meta=project_meta,
        metric_overrides=metric_overrides,
    )
    benchmark = _metrics_matrix(
        kind="benchmark",
        projects=projects,
        names=names,
        profiles=profiles,
        amounts=amounts,
        dictionaries=dictionaries,
        project_meta=project_meta,
        metric_overrides=metric_overrides,
    )
    contracts = _contract_metric_table(
        fetchall,
        org_id=org_id,
        project_ids=tuple(projects),
        profiles=profiles,
        names=names,
        dictionaries=dictionaries,
        metric_overrides=metric_overrides,
    )
    available_benchmark_pairs = [
        (label, field)
        for label, field in (
            ("建筑面积", "building_area"),
            ("生活面积", "living_area"),
            ("车库面积", "garage_area"),
            ("外墙面积", "exterior_wall_area"),
            ("屋面面积", "roof_area"),
        )
        if any(_float(profile.get(field)) > 0 for profile in profiles.values())
    ]
    return {
        "schema_version": "metrics_widget.v1",
        "semantic_contract_version": "system_identity.v1",
        "building": building,
        "benchmark": benchmark,
        "contract": contracts,
        "available_benchmarks": [label for label, _field in available_benchmark_pairs],
        "available_benchmark_keys": [field for _label, field in available_benchmark_pairs],
    }


def project_budget_widget_payload(native: Mapping[str, Any]) -> dict[str, Any]:
    versions = [dict(row) for row in native.get("versions") or []]
    tabs = [dict(row) for row in native.get("tabs") or []]
    project_id = _text(native.get("project_id"))
    for row in versions:
        row.setdefault("project_id", project_id)
    for row in tabs:
        row.setdefault("project_id", project_id)
    project_ids = [_text(value) for value in native.get("project_ids") or [] if _text(value)]
    if not project_ids and project_id and project_id != "__org__":
        project_ids = [project_id]
    current_by_project: dict[str, dict[str, Any]] = {}
    for row in versions:
        row_project_id = _text(row.get("project_id"))
        if not row_project_id:
            continue
        prior = current_by_project.get(row_project_id)
        if prior is None or (bool(row.get("is_current")) and not bool(prior.get("is_current"))):
            current_by_project[row_project_id] = row
    current_versions = [
        current_by_project[value]
        for value in project_ids
        if value in current_by_project
    ]
    if not current_versions:
        current_versions = list(current_by_project.values())
    current = current_versions[0] if len(current_versions) == 1 else None
    source_declared_budget = sum(
        _float(row.get("budget_amount")) for row in current_versions
    )
    financial_contract = native.get("financial_contract")
    contract_metrics = (
        dict(financial_contract.get("metrics") or {})
        if isinstance(financial_contract, Mapping)
        else {}
    )
    budget_warnings = [
        dict(item)
        for item in (
            financial_contract.get("warnings") or ()
            if isinstance(financial_contract, Mapping)
            else ()
        )
        if isinstance(item, Mapping)
        and _text(item.get("code")) == "budget.declared_total_mismatch"
    ]
    warning_by_project = {
        _text(item.get("project_id")): item
        for item in budget_warnings
        if _text(item.get("project_id"))
    }
    for row in current_versions:
        declared = _float(row.get("budget_amount"))
        warning = warning_by_project.get(_text(row.get("project_id")))
        calculated = (
            _float(warning.get("calculated_detail_total"))
            if warning is not None
            else declared
        )
        row["source_declared_budget_amount"] = declared
        row["authoritative_budget_amount"] = calculated
        row["budget_total_difference"] = calculated - declared
    authoritative_budget = (
        _float(contract_metrics.get("budget_amount"))
        if "budget_amount" in contract_metrics
        else source_declared_budget
    )
    return {
        "schema_version": "project_budget_widget.v1",
        "project_id": project_id,
        "project_ids": project_ids,
        "versions": versions,
        "tabs": tabs,
        "current_version_id": _text((current or {}).get("version_id")),
        "current_version": current,
        "current_versions": current_versions,
        "summary": {
            "budget_amount": authoritative_budget,
            "source_declared_budget_amount": source_declared_budget,
            "budget_total_difference": authoritative_budget - source_declared_budget,
            "budget_warnings": budget_warnings,
            "source_file_name": _text((current or {}).get("source_file_name")),
            "source_sheet_name": _text((current or {}).get("source_sheet_name")),
            "imported_at": _text((current or {}).get("imported_at")),
            "imported_by": _text((current or {}).get("imported_by")),
        },
    }


def cost_report_widget_payload(native: Mapping[str, Any]) -> dict[str, Any]:
    snapshots = [dict(row) for row in native.get("snapshots") or []]
    return {
        "schema_version": "cost_report_widget.v1",
        "snapshots": snapshots,
        "capture_action": {
            "kind": "server_job",
            "method": "POST",
            "path": "/jobs",
            "job_type": "capture_cost_report_snapshot",
            "scope_type": "project",
        },
        "history_action": {
            "kind": "cloud_snapshot_history",
            "method": "GET",
            "path": "/runtime/snapshots",
        },
        "export_authority": "cloud_snapshot_payload",
    }


def _cost_code_dictionary(fetchall: QueryRunner, *, org_id: str) -> dict[str, dict[str, str]]:
    rows = fetchall(
        """select code,description,desc_zh from cloud_cost_code_dict
        where org_id=%s and coalesce(is_deleted,0)=0 order by code""",
        (org_id,),
    )
    out: dict[str, dict[str, str]] = {}
    for row in rows:
        code = _text(row.get("code"))
        if not code:
            continue
        description = _text(row.get("description"))
        out[code] = {
            "desc": _text(row.get("desc_zh")) or description,
            "description": description,
            "combined": f"{code} {description}".strip(),
        }
    return out


def _project_names(
    fetchall: QueryRunner, *, org_id: str, project_ids: tuple[str, ...]
) -> dict[str, str]:
    return {
        _text(row.get("project_id")): _text(row.get("project_name")) or _text(row.get("project_id"))
        for row in fetchall(
            """select project_id,project_name from cloud_project_master
            where org_id=%s and project_id=any(%s::text[]) and coalesce(is_deleted,0)=0""",
            (org_id, list(project_ids)),
        )
    }


def _budget_amounts(
    fetchall: QueryRunner,
    *,
    org_id: str,
    project_ids: tuple[str, ...],
    dictionaries: Mapping[str, Mapping[str, str]],
) -> tuple[dict[str, dict[str, dict[str, Any]]], dict[str, float]]:
    from costflow.services.cost_code_utils import normalise_cost_code
    from costflow.services.project_budget_projection import (
        budget_rows_by_project_and_code,
        code_budget_amount,
        reconciled_budget_allocation,
    )

    out: dict[str, dict[str, dict[str, Any]]] = {project_id: {} for project_id in project_ids}
    totals = {project_id: 0.0 for project_id in project_ids}
    versions = fetchall(
        """select project_id,budget_amount,summary_row_index,summary_row_manual,
                  snapshot_json,column_label_map_json,recognized_json
           from cloud_project_budget_versions
           where org_id=%s and project_id=any(%s::text[]) and is_current=1
             and coalesce(is_deleted,0)=0
           order by project_id,version_id""",
        (org_id, list(project_ids)),
    )
    combined_to_code = {
        _text(value.get("combined")): code
        for code, value in dictionaries.items()
        if _text(value.get("combined"))
    }

    def _resolve(combined: str) -> str:
        text = _text(combined)
        if text in dictionaries:
            return text
        if text in combined_to_code:
            return combined_to_code[text]
        token = normalise_cost_code(text.split()[0] if text.split() else "")
        return token if token in dictionaries else text

    by_project = budget_rows_by_project_and_code(
        versions,
        resolve_cost_code=_resolve,
    )
    for version in versions:
        project_id = _text(version.get("project_id"))
        if project_id:
            allocation = reconciled_budget_allocation(
                by_project.get(project_id, {}),
                authoritative_total=version.get("budget_amount"),
            )
            totals[project_id] = allocation.authoritative_total
    for project_id, rows_by_code in by_project.items():
        for code, rows in rows_by_code.items():
            out.setdefault(project_id, {})[code] = {
                "budget": code_budget_amount(rows),
                "dynamic": 0.0,
                "desc": dictionaries.get(code, {}).get("desc", ""),
            }
    return out, totals


def _p1_financial_amounts(
    fetchall: QueryRunner,
    *,
    org_id: str,
    project_ids: tuple[str, ...],
    dictionaries: Mapping[str, Mapping[str, str]],
) -> tuple[
    dict[str, dict[str, dict[str, Any]]] | None,
    dict[str, float],
    dict[str, float],
]:
    """Adapt the persisted P1 financial authority to the shipping payment shape."""
    from costflow.cost_logic import classify_fee_category
    from costflow.cost_rollup import code_ancestors

    rows = fetchall(
        """select project_id,values,output_revision
        from (
          select distinct on (project_id) project_id,values,output_revision
          from business_project_rollup_rows
          where org_id=%s and project_id=any(%s::text[])
          order by project_id,output_revision desc
        ) latest
        order by project_id""",
        (org_id, list(project_ids)),
    )
    if len(rows) != len(project_ids):
        return None, {}, {}
    amounts: dict[str, dict[str, dict[str, Any]]] = {}
    budget_totals: dict[str, float] = {}
    incurred_totals: dict[str, float] = {}
    dictionary_codes = list(dictionaries)
    parent_codes = {
        ancestor
        for code in dictionary_codes
        for ancestor in code_ancestors(code)
        if ancestor in dictionaries
    }
    for row in rows:
        project_id = _text(row.get("project_id"))
        values = row.get("values")
        if (
            project_id not in project_ids
            or not isinstance(values, Mapping)
            or values.get("financial_authority_profile") != "calculation_2_2_0_p1"
            or not isinstance(values.get("financial_by_cost_code"), list)
        ):
            return None, {}, {}
        facts = {
            _text(fact.get("cost_code")): dict(fact)
            for fact in values["financial_by_cost_code"]
            if isinstance(fact, Mapping) and _text(fact.get("cost_code"))
        }
        project_amounts: dict[str, dict[str, Any]] = {}
        # ``all_codes`` carries the complete dictionary for empty-row rendering.
        # Amount maps stay sparse: serializing every zero-valued dictionary code
        # for every project makes an organization Payment page quadratic without
        # adding product information.
        fact_codes = [code for code in dictionary_codes if code in facts]
        for code in [*fact_codes, *[value for value in facts if value not in dictionaries]]:
            fact = facts.get(code, {})
            has_level_value = any(
                _float(fact.get(field))
                for field in (
                    "own_budget_amount",
                    "own_incurred_amount",
                    "dynamic_amount",
                    "pending_amount",
                    "budget_overrun",
                    "budget_surplus",
                )
            )
            has_level_value = has_level_value or bool(fact.get("has_own_budget"))
            if code in parent_codes and not has_level_value:
                continue
            pending_override = fact.get("pending_override_value")
            budget = _float(fact.get("own_budget_amount"))
            has_own_budget = (
                bool(fact.get("has_own_budget"))
                if "has_own_budget" in fact
                else bool(budget)
            )
            incurred = _float(fact.get("own_incurred_amount"))
            unincurred = (
                _float(pending_override)
                if pending_override not in (None, "")
                else max(0.0, round(budget - incurred, 2))
                if has_own_budget
                else 0.0
            )
            description = _text(dictionaries.get(code, {}).get("description"))
            project_amounts[_p1_payment_code(code)] = {
                "budget": budget,
                "incurred": incurred,
                "unincurred": unincurred,
                "unincurred_display": _optional_float(fact.get("pending_amount")),
                "overrun_display": _optional_float(fact.get("budget_overrun")),
                "surplus_display": _optional_float(fact.get("budget_surplus")),
                "dynamic_display": _float(fact.get("dynamic_amount")),
                "override": (None if pending_override in (None, "") else str(pending_override)),
                "dynamic": round(incurred + unincurred, 2),
                "has_budget": has_own_budget,
                "desc": description,
                "fee_category": classify_fee_category(
                    code,
                    description,
                    _float(fact.get("own_contract_amount")),
                ),
            }
        amounts[project_id] = project_amounts
        budget_totals[project_id] = _float(values.get("summary_budget_amount"))
        incurred_totals[project_id] = _float(values.get("summary_incurred_cost"))
    if set(amounts) != set(project_ids):
        return None, {}, {}
    return amounts, budget_totals, incurred_totals


def _dynamic_events(
    fetchall: QueryRunner, *, org_id: str, project_ids: tuple[str, ...]
) -> list[tuple[str, str, date, float]]:
    rows = fetchall(
        """with scoped_leaves as materialized (
             select scoped.org_id,scoped.source_key,scoped.record_key,
                    scoped.row_id,scoped.record_id,
                    scoped.recognized_project_id as project_id,
                    scoped.recognized_cost_code,scoped.cost_code,
                    scoped.split_amount
             from business_flow_projection_leaf_rows scoped
             where scoped.org_id=%s
               and scoped.is_leaf=true
               and scoped.recognized_project_id=any(%s::text[])
           )
           select leaf.project_id,
                  coalesce(nullif(leaf.recognized_cost_code,''),leaf.cost_code)
                    as cost_code,
                   sum(leaf.split_amount) as split_amount,
                   source.request_no,source.flow_type,source.status,
                  cell.value as dynamic_override
           from scoped_leaves leaf
           left join cell_state cell on cell.org_id=leaf.org_id
             and cell.record_id=leaf.record_id and cell.column='include_in_dynamic'
             and coalesce(cell.is_deleted,0)=0
           cross join lateral (
             select selected.request_no,selected.flow_type,selected.status
             from source_transactions selected
             where selected.source_key=leaf.source_key
               and selected.record_key=leaf.record_key
               and coalesce(selected.is_deleted,0)=0
               and (
                 lower(btrim(coalesce(cell.value,'')))
                   in ('是','yes','true','1')
                 or (
                   lower(btrim(coalesce(cell.value,'')))
                     not in ('是','yes','true','1','否','no','false','0')
                   and btrim(coalesce(selected.flow_type,'')) in (
                     'Speed Lark',
                     'Ramp',
                     'Payment - Project Expense (Hard Cost)'
                   )
                   and btrim(coalesce(selected.status,'')) in (
                     'Approved',
                     'Under Review',
                     'Ramp'
                   )
                 )
               )
              offset 0
            ) source
           group by leaf.project_id,
                    coalesce(nullif(leaf.recognized_cost_code,''),leaf.cost_code),
                    source.request_no,source.flow_type,source.status,cell.value""",
        (org_id, list(project_ids)),
    )
    events: list[tuple[str, str, date, float]] = []
    requested_projects = set(project_ids)
    for row in rows:
        if not _is_dynamic(row):
            continue
        paid_at = _payment_date(row.get("request_no"))
        project_id = _text(row.get("project_id"))
        if paid_at and project_id in requested_projects:
            events.append(
                (
                    project_id,
                    _text(row.get("cost_code")) or UNCATEGORIZED_COST_CODE_BUCKET_ID,
                    paid_at,
                    _float(row.get("split_amount")),
                )
            )
    off_process = fetchall(
        """select parent.project_id,parent.cost_code,sum(payment.amount) as amount,
                  payment.paid_at as pay_date
           from cloud_off_process_payments payment
           join cloud_off_process_cost parent
             on parent.off_process_cost_id=payment.off_process_cost_id
           where payment.org_id=%s and parent.project_id=any(%s::text[])
              and coalesce(payment.is_deleted,0)=0 and coalesce(parent.is_deleted,0)=0
              and lower(coalesce(parent.include_in_dynamic,'')) not in ('no','false','0','否')
           group by parent.project_id,parent.cost_code,payment.paid_at""",
        (org_id, list(project_ids)),
    )
    for row in off_process:
        paid_at = _payment_date(row.get("pay_date"))
        project_id = _text(row.get("project_id"))
        if paid_at and project_id:
            events.append(
                (
                    project_id,
                    _text(row.get("cost_code")) or UNCATEGORIZED_COST_CODE_BUCKET_ID,
                    paid_at,
                    _float(row.get("amount")),
                )
            )
    return events


def _p1_payment_code(code: str) -> str:
    return UNCATEGORIZED_COST_CODE_BUCKET_ID if code == "(unrecognized)" else code


def _empty_timeline(project_id: str) -> dict[str, Any]:
    return {
        "project_id": project_id,
        "months": [],
        "by_code": {},
        "code_total": {},
    }


def _legacy_payment_amounts(
    amounts: Mapping[str, Mapping[str, Mapping[str, Any]]],
) -> dict[str, dict[str, dict[str, Any]]]:
    """Keep the released 2.2.3 amount-map keys while adding semantic peers."""

    out: dict[str, dict[str, dict[str, Any]]] = {}
    for project_id, by_code in amounts.items():
        legacy_by_code: dict[str, dict[str, Any]] = {}
        for code, values in by_code.items():
            legacy_code = "(未分类)" if code == UNCATEGORIZED_COST_CODE_BUCKET_ID else code
            legacy_by_code[str(legacy_code)] = dict(values)
        out[str(project_id)] = legacy_by_code
    return out


def _payment_amount_code_keys(
    amounts: Mapping[str, Mapping[str, Mapping[str, Any]]],
) -> dict[str, dict[str, str]]:
    return {
        str(project_id): {
            ("(未分类)" if code == UNCATEGORIZED_COST_CODE_BUCKET_ID else str(code)): str(code)
            for code in by_code
        }
        for project_id, by_code in amounts.items()
    }


def _legacy_payment_timeline(
    timeline: Mapping[str, Any],
    *,
    granularity: str,
) -> dict[str, Any]:
    periods = [
        _legacy_payment_period(period, granularity=granularity)
        for period in timeline.get("months") or ()
    ]
    by_code: dict[str, dict[str, float]] = {}
    for code, values in dict(timeline.get("by_code") or {}).items():
        legacy_code = "(未识别)" if code == UNCATEGORIZED_COST_CODE_BUCKET_ID else str(code)
        by_code[legacy_code] = {
            _legacy_payment_period(period, granularity=granularity): float(amount or 0.0)
            for period, amount in dict(values).items()
        }
    return {
        "project_id": str(timeline.get("project_id") or ""),
        "months": periods,
        "period_keys": [str(period) for period in timeline.get("months") or ()],
        "by_code": by_code,
        "cost_code_keys": {
            ("(未识别)" if code == UNCATEGORIZED_COST_CODE_BUCKET_ID else str(code)): str(code)
            for code in dict(timeline.get("by_code") or {})
        },
        "code_total": {
            ("(未识别)" if code == UNCATEGORIZED_COST_CODE_BUCKET_ID else str(code)): float(
                amount or 0.0
            )
            for code, amount in dict(timeline.get("code_total") or {}).items()
        },
    }


def _legacy_payment_period(value: object, *, granularity: str) -> str:
    text = str(value or "")
    if granularity != "half_month":
        return text
    match = re.fullmatch(r"(\d{2}M\d+)H([12])", text)
    if match is None:
        return text
    return f"{match.group(1)}{'上' if match.group(2) == '1' else '下'}"


def _optional_float(value: Any) -> float | None:
    return None if value is None else _float(value)


def _is_dynamic(row: Mapping[str, Any]) -> bool:
    override = _text(row.get("dynamic_override")).casefold()
    if override in {"是", "yes", "true", "1"}:
        return True
    if override in {"否", "no", "false", "0"}:
        return False
    return _text(row.get("flow_type")) in {
        "Speed Lark",
        "Ramp",
        "Payment - Project Expense (Hard Cost)",
    } and _text(row.get("status")) in {"Approved", "Under Review", "Ramp"}


def _timelines(
    events: Sequence[tuple[str, str, date, float]], *, granularity: str
) -> dict[str, dict[str, Any]]:
    return _timelines_by_granularity(events, granularities=(granularity,))[granularity]


def _timelines_by_granularity(
    events: Sequence[tuple[str, str, date, float]],
    *,
    granularities: Sequence[str] = GRANULARITIES,
) -> dict[str, dict[str, dict[str, Any]]]:
    clean_granularities = tuple(dict.fromkeys(granularities))
    grouped: dict[str, dict[str, dict[str, dict[str, float]]]] = {
        granularity: {} for granularity in clean_granularities
    }
    project_ranges: dict[str, tuple[date, date]] = {}
    for project_id, code, paid_at, amount in events:
        old_range = project_ranges.get(project_id)
        project_ranges[project_id] = (
            (paid_at, paid_at)
            if old_range is None
            else (min(old_range[0], paid_at), max(old_range[1], paid_at))
        )
        for granularity in clean_granularities:
            period = _period_key(paid_at, granularity)
            by_period = grouped[granularity].setdefault(project_id, {}).setdefault(code, {})
            by_period[period] = round(by_period.get(period, 0.0) + amount, 2)
    output: dict[str, dict[str, dict[str, Any]]] = {}
    for granularity, by_project in grouped.items():
        timelines: dict[str, dict[str, Any]] = {}
        for project_id, codes in by_project.items():
            first, last = project_ranges[project_id]
            periods = _period_range(first, last, granularity)
            by_code = {
                code: {period: round(values.get(period, 0.0), 2) for period in periods}
                for code, values in codes.items()
            }
            timelines[project_id] = {
                "project_id": project_id,
                "months": periods,
                "by_code": by_code,
                "code_total": {
                    code: round(sum(values.values()), 2) for code, values in by_code.items()
                },
            }
        output[granularity] = timelines
    return output


def _metrics_matrix(
    *,
    kind: str,
    projects: list[str],
    names: Mapping[str, str],
    profiles: Mapping[str, Mapping[str, Any]],
    amounts: Mapping[str, Mapping[str, Mapping[str, Any]]],
    dictionaries: Mapping[str, Mapping[str, Any]],
    project_meta: Mapping[str, Mapping[str, str]],
    metric_overrides: Mapping[tuple[str, str], Mapping[str, Any]],
) -> dict[str, Any]:
    fixed_columns = [
        _column("mx_code", "Cost Code", "mx_fixed"),
        _column("mx_desc", "科目中文描述", "mx_fixed"),
    ]
    if kind == "benchmark":
        fixed_columns.append(_column("mx_benchmark", "基准指标", "mx_fixed", editable=True))
        suffixes = (
            ("qty", "基准工程量"),
            ("budget", "预算金额"),
            ("budget_per_benchmark", "预算基准单方"),
            ("dynamic", "动态成本"),
            ("dynamic_per_benchmark", "动态基准单方"),
        )
    else:
        suffixes = (
            ("budget", "预算金额"),
            ("budget_per_building", "预算建面单方"),
            ("budget_per_living", "预算生活面积单方"),
            ("dynamic", "动态成本"),
            ("dynamic_per_building", "动态建面单方"),
            ("dynamic_per_living", "动态生活面积单方"),
        )
    columns = list(fixed_columns)
    groups = {"mx_fixed": ""}
    mid_labels: dict[str, list[str]] = {}
    for project_id in projects:
        group = f"mx_p::{project_id}"
        groups[group] = names.get(project_id, project_id)
        for suffix, label in suffixes:
            key = f"{project_id}::{suffix}"
            columns.append(_column(key, label, group, amount=True))
            if kind == "building":
                area_kind = "建筑面积" if suffix.startswith("budget") else "生活面积"
                mid_labels[key] = [area_kind, f"mid::{project_id}::{area_kind}"]
    rows: list[dict[str, Any]] = []
    for code in dictionaries:
        override_key = f"code-{code}"
        override = metric_overrides.get((override_key, "mx_benchmark"), {})
        benchmark_name = _text(override.get("value")) or "建筑面积"
        cells: dict[str, Any] = {
            "mx_code": dictionaries[code].get("combined", code),
            "mx_desc": dictionaries[code].get("desc", ""),
        }
        if kind == "benchmark":
            cells["mx_benchmark"] = benchmark_name
        for project_id in projects:
            entry = amounts.get(project_id, {}).get(code, {})
            budget = _float(entry.get("budget"))
            dynamic = _float(entry.get("dynamic"))
            profile = profiles.get(project_id, {})
            building = _float(profile.get("building_area"))
            living = _float(profile.get("living_area"))
            if kind == "benchmark":
                benchmark_quantity = _benchmark_quantity(profile, benchmark_name)
                cells.update(
                    {
                        f"{project_id}::qty": benchmark_quantity,
                        f"{project_id}::budget": budget,
                        f"{project_id}::budget_per_benchmark": _divide(budget, benchmark_quantity),
                        f"{project_id}::dynamic": dynamic,
                        f"{project_id}::dynamic_per_benchmark": _divide(
                            dynamic, benchmark_quantity
                        ),
                    }
                )
            else:
                cells.update(
                    {
                        f"{project_id}::budget": budget,
                        f"{project_id}::budget_per_building": _divide(budget, building),
                        f"{project_id}::budget_per_living": _divide(budget, living),
                        f"{project_id}::dynamic": dynamic,
                        f"{project_id}::dynamic_per_building": _divide(dynamic, building),
                        f"{project_id}::dynamic_per_living": _divide(dynamic, living),
                    }
                )
        rows.append(
            {
                "row_id": f"mx-{'bench' if kind == 'benchmark' else 'build'}-{code}",
                "cells": cells,
                "raw_cells": {"cost_code": code},
                "cost_code_level": int(dictionaries[code].get("level") or 3),
                "editable_override": ["mx_benchmark"] if kind == "benchmark" else [],
                "field_mutations": (
                    {
                        "mx_benchmark": _mutation_descriptor(
                            entity_type="custom_cell_value",
                            entity_id=f"metrics:{override_key}:mx_benchmark",
                            field_key="mx_benchmark",
                            expected_revision=int(override.get("revision") or 0),
                            payload={
                                "view_key": "metrics",
                                "row_key": override_key,
                                "column_key": "mx_benchmark",
                            },
                        )
                    }
                    if kind == "benchmark"
                    else {}
                ),
            }
        )
    return {
        "columns": columns,
        "rows": rows,
        "group_labels": groups,
        "mid_labels": mid_labels,
        "project_meta": {key: dict(value) for key, value in project_meta.items()},
    }


def _contract_metric_table(
    fetchall: QueryRunner,
    *,
    org_id: str,
    project_ids: tuple[str, ...],
    profiles: Mapping[str, Mapping[str, Any]],
    names: Mapping[str, str],
    dictionaries: Mapping[str, Mapping[str, Any]],
    metric_overrides: Mapping[tuple[str, str], Mapping[str, Any]],
) -> dict[str, Any]:
    rows = fetchall(
        """select c.id as contract_id,c.contract_name,c.vendor_name,c.signed_date,c.remark,
                  c.revision as contract_revision,
                  l.id as line_id,coalesce(nullif(l.project_id,''),c.project_id) as project_id,
                  l.scope_cost_code as cost_code,l.split_amount
           from cloud_contract_ledger c
           left join cloud_contract_ledger_lines l on l.org_id=c.org_id and l.contract_id=c.id
             and coalesce(l.is_deleted,0)=0
           where c.org_id=%s and coalesce(c.is_deleted,0)=0
             and (c.project_id=any(%s::text[]) or l.project_id=any(%s::text[]))
           order by c.id,l.id""",
        (org_id, list(project_ids), list(project_ids)),
    )
    columns = [
        _column(key, label, "mx_contract", editable=editable, amount=amount)
        for key, label, amount, editable in (
            ("mc_seq", "序号", False, False),
            ("mc_scope", "合同范围", False, False),
            ("mc_code", "对应Cost Code", False, False),
            ("mc_desc", "科目中文描述", False, False),
            ("mc_amount", "合同拆分Cost Code金额", True, False),
            ("mc_per_building", "建面单方", True, False),
            ("mc_per_living", "生活面积单方", True, False),
            ("mc_per_benchmark", "其他指标单方", True, False),
            ("mc_benchmark", "指标名称", False, True),
            ("mc_project", "项目名称", False, False),
            ("mc_building", "建筑面积", True, False),
            ("mc_living", "生活面积", True, False),
            ("mc_vendor", "供应商单位", False, False),
            ("mc_signed", "签约报价时间", False, False),
            ("mc_remark", "备注", False, True),
        )
    ]
    output: list[dict[str, Any]] = []
    for index, row in enumerate(rows, start=1):
        contract_id = _text(row.get("contract_id"))
        override_key = f"contract-{contract_id}"
        override = metric_overrides.get((override_key, "mc_benchmark"), {})
        benchmark_name = _text(override.get("value")) or "建筑面积"
        project_id = _text(row.get("project_id"))
        code = _text(row.get("cost_code"))
        amount = _float(row.get("split_amount"))
        profile = profiles.get(project_id, {})
        building = _float(profile.get("building_area"))
        living = _float(profile.get("living_area"))
        benchmark_quantity = _benchmark_quantity(profile, benchmark_name)
        output.append(
            {
                "row_id": f"mc-{row.get('line_id') or row.get('contract_id')}-{index}",
                "cells": {
                    "mc_seq": index,
                    "mc_scope": _text(row.get("contract_name")),
                    "mc_code": dictionaries.get(code, {}).get("combined", code),
                    "mc_desc": dictionaries.get(code, {}).get("desc", ""),
                    "mc_amount": amount,
                    "mc_per_building": _divide(amount, building),
                    "mc_per_living": _divide(amount, living),
                    "mc_per_benchmark": _divide(amount, benchmark_quantity),
                    "mc_benchmark": benchmark_name,
                    "mc_project": names.get(project_id, project_id),
                    "mc_building": building,
                    "mc_living": living,
                    "mc_vendor": _text(row.get("vendor_name")),
                    "mc_signed": _text(row.get("signed_date")),
                    "mc_remark": _text(row.get("remark")),
                },
                "raw_cells": {
                    "contract_id": contract_id,
                    "project_id": project_id,
                    "cost_code": code,
                    "view_key": "metrics_contract",
                },
                "editable_override": ["mc_benchmark", "mc_remark"],
                "field_mutations": {
                    "mc_benchmark": _mutation_descriptor(
                        entity_type="custom_cell_value",
                        entity_id=f"metrics:{override_key}:mc_benchmark",
                        field_key="mc_benchmark",
                        expected_revision=int(override.get("revision") or 0),
                        payload={
                            "view_key": "metrics",
                            "row_key": override_key,
                            "column_key": "mc_benchmark",
                        },
                    ),
                    "mc_remark": _mutation_descriptor(
                        entity_type="contract_ledger",
                        entity_id=contract_id,
                        field_key="remark",
                        expected_revision=int(row.get("contract_revision") or 0),
                        payload={
                            "id": contract_id,
                            "project_id": project_id,
                            "field_key": "remark",
                        },
                    ),
                },
            }
        )
    return {
        "columns": columns,
        "rows": output,
        "group_labels": {"mx_contract": ""},
        "mid_labels": {},
        "project_meta": {},
    }


def _metric_overrides(
    fetchall: QueryRunner,
    *,
    org_id: str,
) -> dict[tuple[str, str], dict[str, Any]]:
    rows = fetchall(
        """select row_key,column_key,value,revision
        from cloud_custom_cell_values
        where org_id=%s and view_key='metrics' and coalesce(is_deleted,0)=0
          and column_key in ('mx_benchmark','mc_benchmark')""",
        (org_id,),
    )
    return {
        (_text(row.get("row_key")), _text(row.get("column_key"))): dict(row)
        for row in rows
        if _text(row.get("row_key")) and _text(row.get("column_key"))
    }


def _mutation_descriptor(
    *,
    entity_type: str,
    entity_id: str,
    field_key: str,
    expected_revision: int,
    payload: Mapping[str, Any],
) -> dict[str, Any]:
    return {
        "operation": "upsert",
        "entity_type": entity_type,
        "entity_id": entity_id,
        "field_key": field_key,
        "expected_revision": expected_revision,
        "payload": dict(payload),
    }


def _column(
    key: str,
    label: str,
    group_id: str,
    *,
    editable: bool = False,
    amount: bool = False,
) -> dict[str, Any]:
    return {
        "key": key,
        "label": label,
        "group_id": group_id,
        "editable": editable,
        "is_amount": amount,
    }


def _payment_date(value: Any) -> date | None:
    digits = re.sub(r"\D", "", _text(value))[:8]
    try:
        return datetime.strptime(digits, "%Y%m%d").date()
    except ValueError:
        return None


def _period_key(value: date, granularity: str) -> str:
    if granularity == "quarter":
        return f"{value.year % 100}Q{(value.month - 1) // 3 + 1}"
    if granularity == "week":
        iso = value.isocalendar()
        return f"{iso.year % 100}W{iso.week:02d}"
    if granularity == "half_month":
        return f"{value.year % 100}M{value.month}H{1 if value.day <= 15 else 2}"
    return f"{value.year % 100}M{value.month}"


def _period_range(first: date, last: date, granularity: str) -> list[str]:
    values: list[str] = []
    seen: set[str] = set()
    current = first
    while current <= last:
        key = _period_key(current, granularity)
        if key not in seen:
            seen.add(key)
            values.append(key)
        current += timedelta(days=1)
    return values


def _code_level(code: str) -> int:
    parts = [part for part in str(code).split("-") if part]
    return max(1, min(len(parts), 3))


def _divide(amount: float, denominator: float) -> float | None:
    return None if not denominator else round(amount / denominator, 2)


def _benchmark_quantity(profile: Mapping[str, Any], label: str) -> float:
    field = {
        "建筑面积": "building_area",
        "生活面积": "living_area",
        "车库面积": "garage_area",
        "外墙面积": "exterior_wall_area",
        "屋面面积": "roof_area",
    }.get(_text(label), "building_area")
    return _float(profile.get(field))


def _float(value: Any) -> float:
    try:
        return round(float(value or 0.0), 2)
    except (TypeError, ValueError):
        return 0.0


def _text(value: Any) -> str:
    return str(value or "").strip()

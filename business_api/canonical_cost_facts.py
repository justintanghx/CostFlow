"""Canonical row-level Flow facts consumed by every cost projection.

Total Flow is the only place that recognizes and splits source transactions.
This module exposes that persisted leaf authority as one PostgreSQL CTE so
Cost Code and its downstream projections cannot independently reinterpret
project, Cost Code, amount, or dynamic-cost membership.
"""

from __future__ import annotations

from .financial_authority import p1_effective_in_dynamic_sql
from .leaf_cell_overrides import effective_recognized_code_sql, leaf_override_sql
from .project_grouping import project_group_sql

CANONICAL_FLOW_COST_FACT_INTERFACE = "canonical_flow_cost_facts.v1"


def flow_original_project_sql() -> str:
    """Read the same original caption for FLOW, its filters and financial drilldowns."""
    return ("coalesce(case when source.source_key='ramp' then nullif(source.desc_project,'') end, "
            "nullif(source.sw_project_addr, ''), nullif(source.desc_project_addr, ''), source.desc_project, '')")


def effective_contract_ids_sql(*, override_alias: str = "override", attribution_alias: str = "attribution") -> str:
    """Unresolved retained manual IDs are locked choices, never deductions.

    Their original values remain in the input table and recovery journal. A
    matching active ID alone does not prove that the restored association is
    valid. Returning an explicit empty list also prevents automatic fallback.
    """
    if not override_alias.isidentifier() or not attribution_alias.isidentifier():
        raise ValueError("contract assignment aliases must be identifiers")
    return (f"case when coalesce(nullif({override_alias}.raw_json,''),'{{}}')::jsonb "
            "#>> '{contract_rebuild,status}' = 'pending_restore' then '[]' "
            f"else coalesce({override_alias}.contract_ids_json,"
            f"{attribution_alias}.contract_ids_json,'[]') end")


def source_currency_cost_eligible_sql(*, leaf_alias: str = "leaf") -> str:
    """Consume the verified source warning, without reinterpreting manual data."""
    if not leaf_alias.isidentifier():
        raise ValueError("leaf alias must be an identifier")
    return (f"not (coalesce({leaf_alias}.warning_flags,'[]'::jsonb) "
            "? 'source_currency_unsupported_or_ambiguous')")


def canonical_flow_cost_facts_cte(*, name: str = "canonical_flow_cost_facts", project_scoped: bool = False,
                                  materialized: bool = False, record_scoped: bool = False, row_scoped: bool = False) -> str:
    """Return the bounded-org CTE for authoritative Flow leaf cost facts.

    The default CTE owns one ``%s`` parameter: the organization id.  It is explicitly
    non-materialized so each consumer's indexed project/record predicate can
    be pushed into the leaf scan.  Consumers may filter or aggregate its rows
    but must not repeat recognition, source-field fallback, amount-overlay, or
    dynamic-membership rules. Single-project consumers may set ``project_scoped``
    to materialize their leaf input before joining sources. This owns two extra
    leading parameters (organization id, project id array), preventing a source
    scan over the entire organization for each independently published project.
    A consumer with many outer joins may also materialize the canonical CTE to
    keep those joins from expanding its source/overlay planning unit.
    ``record_scoped`` similarly binds exact (source, record) identities before
    the joins, owning three leading parameters: org, source keys, record keys.
    """

    if not name.isidentifier():
        raise ValueError("canonical cost fact CTE name must be an identifier")
    if sum((project_scoped, record_scoped, row_scoped)) > 1:
        raise ValueError("canonical leaf input must use one explicit scope")
    effective = p1_effective_in_dynamic_sql(
        source_alias="source",
        cell_alias="include_state",
    )
    effective = leaf_override_sql("include_in_dynamic", f"case when {effective} then 'yes' else 'no' end")
    effective = f"case when {source_currency_cost_eligible_sql()} then {effective} else 'no' end"
    remark = leaf_override_sql("remark", "coalesce(remark_state.value,source.remark,'')")
    dynamic_override = leaf_override_sql("include_in_dynamic", "coalesce(include_state.value,'')")
    leaf_relation = "business_flow_projection_leaf_rows"
    scoped_input = ""
    if project_scoped:
        leaf_relation = f"{name}_project_leaves"
        scoped_input = f"""{leaf_relation} as materialized (
          select * from business_flow_projection_leaf_rows
          where org_id=%s and is_leaf=true and {project_group_sql("business_flow_projection_leaf_rows")}=any(%s)
        ), """
    elif record_scoped:
        leaf_relation = f"{name}_record_leaves"
        scoped_input = f"""{leaf_relation} as materialized (
          select * from business_flow_projection_leaf_rows
          where org_id=%s and is_leaf=true and (source_key,record_key) in (
            select * from unnest(%s::text[],%s::text[]))
        ), """
    elif row_scoped:
        leaf_relation = f"{name}_row_leaves"
        scoped_input = f"""{leaf_relation} as materialized (
          select * from business_flow_projection_leaf_rows
          where org_id=%s and is_leaf=true and row_id=any(%s::text[])
        ), """
    return f"""
    {scoped_input}{name} as {"materialized" if materialized else "not materialized"} (
      select /* {CANONICAL_FLOW_COST_FACT_INTERFACE} */
             leaf.org_id,leaf.source_key,leaf.record_key,leaf.record_id,
             leaf.row_id,leaf.parent_row_id,leaf.level,leaf.sort_order,
             {project_group_sql()} as project_id,
             leaf.recognized_project_id,leaf.recognized_project_name,
             leaf.recognized_project_state,
             leaf.recognized_cost_code,leaf.recognized_cost_code_desc,
             leaf.recognized_cost_code_state,
             manual.leaf_overrides_json::jsonb->>'recognized_vendor_id' as leaf_vendor_id,
             manual.leaf_overrides_json::jsonb->>'recognized_vendor_name' as leaf_vendor_name,
             coalesce(manual.leaf_overrides_json::jsonb->>'attributed_contract','') as allocation_line_id,
             leaf.cost_code as split_cost_code,
             coalesce(nullif({effective_recognized_code_sql()},''),'(unrecognized)') as cost_code,
             coalesce(leaf.split_amount,0)::numeric as split_amount,
             leaf.split_basis as projection_split_basis,
             leaf.warning_flags,leaf.is_user_modified,leaf.output_revision,
             leaf.contract_allocation,
             source.source_row,source.amount as source_flow_amount,
             coalesce(nullif(amount_state.value,''),source.amount) as flow_amount,
             source.request_no,source.flow_type,source.status as flow_status,
             source.desc_reason as flow_reason,
             source.desc_details as flow_details,
             {flow_original_project_sql()} as flow_project,
             coalesce(nullif(source.sw_cost_code,''),
                      source.desc_cost_code,'') as flow_cost_code,
             source.payer,source.payee,source.has_attachment,
             source.attachment_count,source.raw_json,source.url as attachment,
             source.split_row_type,source.split_basis,
             source.remark as source_remark,
             {remark} as remark,
             {dynamic_override} as include_in_dynamic_override,
             {effective} as include_in_dynamic,
             coalesce(include_state.revision,0) as include_in_dynamic_revision,
             coalesce(amount_state.revision,0) as flow_amount_override_revision,
             coalesce(remark_state.revision,0) as remark_state_revision
      from {leaf_relation} leaf
      join source_transactions source
        on source.org_id=leaf.org_id
       and source.source_key=leaf.source_key
       and source.record_key=leaf.record_key
       and coalesce(source.is_deleted,0)=0
      left join cell_state include_state
        on include_state.org_id=leaf.org_id
       and include_state.record_id=leaf.record_id
       and include_state.column='include_in_dynamic'
       and coalesce(include_state.is_deleted,0)=0
      left join split_rows manual on manual.org_id=leaf.org_id and manual.row_id=leaf.row_id
       and coalesce(manual.is_deleted,0)=0
      left join cell_state amount_state
        on amount_state.org_id=leaf.org_id
       and amount_state.record_id=leaf.record_id
       and amount_state.column='amount'
       and coalesce(amount_state.is_deleted,0)=0
      left join cell_state remark_state
        on remark_state.org_id=leaf.org_id
       and remark_state.record_id=leaf.record_id
       and remark_state.column='remark'
       and coalesce(remark_state.is_deleted,0)=0
      where leaf.org_id=%s and leaf.is_leaf=true
        and {project_group_sql()} is not null
        and (leaf.recognized_project_state in
            ('confirmed','suggested','manual_override','user')
          or nullif(btrim(leaf.recognized_project_id),'') is null)
    )
    """.strip()

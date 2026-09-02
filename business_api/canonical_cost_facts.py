"""Canonical row-level Flow facts consumed by every cost projection.

Total Flow is the only place that recognizes and splits source transactions.
This module exposes that persisted leaf authority as one PostgreSQL CTE so
Cost Code and its downstream projections cannot independently reinterpret
project, Cost Code, amount, or dynamic-cost membership.
"""

from __future__ import annotations

from .financial_authority import p1_effective_in_dynamic_sql

CANONICAL_FLOW_COST_FACT_INTERFACE = "canonical_flow_cost_facts.v1"


def canonical_flow_cost_facts_cte(*, name: str = "canonical_flow_cost_facts") -> str:
    """Return the bounded-org CTE for authoritative Flow leaf cost facts.

    The CTE owns one ``%s`` parameter: the organization id.  It is explicitly
    non-materialized so each consumer's indexed project/record predicate can
    be pushed into the leaf scan.  Consumers may filter or aggregate its rows
    but must not repeat recognition, source-field fallback, amount-overlay, or
    dynamic-membership rules.
    """

    if not name.isidentifier():
        raise ValueError("canonical cost fact CTE name must be an identifier")
    effective = p1_effective_in_dynamic_sql(
        source_alias="source",
        cell_alias="include_state",
    )
    return f"""
    {name} as not materialized (
      select /* {CANONICAL_FLOW_COST_FACT_INTERFACE} */
             leaf.org_id,leaf.source_key,leaf.record_key,leaf.record_id,
             leaf.row_id,leaf.parent_row_id,leaf.level,leaf.sort_order,
             leaf.recognized_project_id as project_id,
             leaf.recognized_project_id,leaf.recognized_project_name,
             leaf.recognized_project_state,
             leaf.recognized_cost_code,leaf.recognized_cost_code_desc,
             leaf.recognized_cost_code_state,
             leaf.cost_code as split_cost_code,
             coalesce(nullif(leaf.recognized_cost_code,''),
                      nullif(leaf.cost_code,''),'(unrecognized)') as cost_code,
             coalesce(leaf.split_amount,0)::numeric as split_amount,
             leaf.split_basis as projection_split_basis,
             leaf.warning_flags,leaf.is_user_modified,leaf.output_revision,
             source.source_row,source.amount as source_flow_amount,
             coalesce(nullif(amount_state.value,''),source.amount) as flow_amount,
             source.request_no,source.flow_type,source.status as flow_status,
             source.desc_reason as flow_reason,
             source.desc_details as flow_details,
             coalesce(nullif(source.sw_project_addr,''),
                      nullif(source.desc_project_addr,''),
                      source.desc_project,'') as flow_project,
             coalesce(nullif(source.sw_cost_code,''),
                      source.desc_cost_code,'') as flow_cost_code,
             source.payer,source.payee,source.has_attachment,
             source.attachment_count,source.raw_json,source.url as attachment,
             source.split_row_type,source.split_basis,
             source.remark as source_remark,
             coalesce(remark_state.value,source.remark,'') as remark,
             coalesce(include_state.value,'') as include_in_dynamic_override,
             case when {effective} then 'yes' else 'no' end as include_in_dynamic,
             coalesce(include_state.revision,0) as include_in_dynamic_revision,
             coalesce(amount_state.revision,0) as flow_amount_override_revision,
             coalesce(remark_state.revision,0) as remark_state_revision
      from business_flow_projection_leaf_rows leaf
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
        and nullif(btrim(leaf.recognized_project_id),'') is not null
        and leaf.recognized_project_state in
            ('confirmed','suggested','manual_override','user')
    )
    """.strip()

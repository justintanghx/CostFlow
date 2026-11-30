"""Verify FLOW generations produced by a completed contract correction."""


COMPLETED_ATTRIBUTION_SUCCESSORS_SQL = """
-- A contract correction advances only the leaves whose assignment changed.
        -- All billable siblings must carry that same completed attribution receipt.
        select r.source_key,r.record_key,contract.status,true from record_revisions r
        join business_compute_jobs contract on contract.job_type='recalculate_contract_rollups'
          and contract.status='succeeded' and contract.cancel_requested_at is null
        join business_contract_rollup_outputs published on published.job_id=contract.job_id
          and published.output_revision=contract.output_revision
        join business_mutations a using(audit_id,operation_id)
        join business_compute_jobs f on (f.audit_id,f.operation_id,f.source_batch_id,f.source_key)=
          (contract.audit_id,contract.operation_id,contract.source_batch_id,contract.source_key)
          and f.job_type='rebuild_split_rows' and f.status='succeeded' and f.cancel_requested_at is null
          and f.request_scope->'source_records' @> jsonb_build_array(jsonb_build_object(
              'source_key',r.source_key,'record_key',r.record_key))
        join business_flow_projection_outputs split on split.output_revision=f.output_revision
          and split.source_batch_id=f.source_batch_id and split.source_key=f.source_key
        join business_flow_projection_outputs successor on successor.output_revision=r.current_revision
          and successor.source_key='' and successor.source_batch_id=''
        join business_vendor_resolution_rows vr on vr.org_id=%s and (vr.source_key,vr.record_key)=(r.source_key,r.record_key)
          and vr.source_batch_id=r.record_batch and vr.flow_output_revision=r.current_revision
        join business_compute_jobs v on (v.audit_id,v.operation_id,v.source_batch_id,v.source_key)=
          (f.audit_id,f.operation_id,f.source_batch_id,f.source_key) and v.job_type='rebuild_vendor_resolution'
          and v.status='succeeded' and v.cancel_requested_at is null and vr.output_revision=v.output_revision
        join business_vendor_resolution_outputs vp on vp.job_id=v.job_id and vp.output_revision=v.output_revision
          and vp.source_batch_id=v.source_batch_id and vp.flow_output_revision>=f.output_revision
        where a.operation='import' and (
            (a.entity_type='source_rows' and a.entity_id=f.source_key
             and a.payload->>'source_batch_id'=f.source_batch_id
             and contract.request_scope->>'source_contract_attribution_stage'='true'
             and contract.request_scope->'source_records' @> jsonb_build_array(jsonb_build_object(
                 'source_key',r.source_key,'record_key',r.record_key))
             and contract.output_detail#>>'{source_contract_attribution,flow_successor_revision}'=r.current_revision::text
             and (v.output_detail->>'source_contract_attribution_job_id'=contract.job_id
                  or contract.request_scope->>'source_global_vendor_job_id'=v.job_id))
            or (a.entity_type='contract_ledger' and a.entity_id='contract_ledger'
                and contract.request_scope->>'source_contract_rebuild'='true'
                and f.request_scope->>'source_contract_rebuild'='true'
                and v.request_scope=f.request_scope
                and contract.request_scope#>>'{source_schedule_import,source_id}'='sfh_contracts'
                and contract.request_scope->'source_schedule_import'=f.request_scope->'source_schedule_import'
                and contract.request_scope->>'scope_kind'=f.request_scope->>'scope_kind'
                and ((contract.request_scope->>'scope_kind'='global'
                      and contract.request_scope->>'global_reason'='explicit_repair')
                     or (contract.request_scope->>'scope_kind'='records'
                         and contract.request_scope->'source_contract_changed_ids'=f.request_scope->'source_contract_changed_ids'
                         and contract.request_scope->'source_records' @> jsonb_build_array(jsonb_build_object(
                             'source_key',r.source_key,'record_key',r.record_key))))
                and (contract.output_detail#>>'{source_contract_attribution,flow_successor_revision}'=r.current_revision::text
                     or (not (contract.output_detail ? 'source_contract_attribution')
                         -- Older receipts omitted the successor. Both immutable manifests
                         -- must originate from the very same PostgreSQL transaction.
                         and published.xmin=successor.xmin and published.xmin::text not in ('0','1','2')
                         and published.created_at=successor.created_at))))
          and r.minimum_split_revision<=f.output_revision and f.output_revision<r.current_revision
          and r.revisions <@ array[f.output_revision,r.current_revision]
          and not exists(select 1 from business_flow_projection_leaf_rows l
              left join business_contract_attribution_rows att on att.org_id=l.org_id and att.row_id=l.row_id
              where l.org_id=vr.org_id and (l.source_key,l.record_key)=(r.source_key,r.record_key) and l.is_leaf
                and att.output_revision is distinct from contract.output_revision)"""


async def proven_vendor_input_corrections(cur, unproven, org_id):
    """Accept a later contract generation only with complete per-record provenance."""
    from psycopg.types.json import Jsonb

    await cur.execute(
        """with requested as (
            select * from jsonb_to_recordset(%s) req(source_key text,record_key text,minimum_split_revision bigint)),
        record_revisions as (
            select q.source_key,q.record_key,q.minimum_split_revision,s.source_batch_id record_batch,
                   array_agg(distinct l.output_revision) revisions,max(l.output_revision) current_revision
            from requested q join source_transactions s using(source_key,record_key)
            join business_flow_projection_leaf_rows l using(org_id,source_key,record_key)
            where s.org_id=%s and s.is_deleted=0
            group by q.source_key,q.record_key,q.minimum_split_revision,s.source_batch_id
            having bool_or(l.is_leaf) and bool_and(l.source_batch_id is not distinct from s.source_batch_id))
        """ + COMPLETED_ATTRIBUTION_SUCCESSORS_SQL,
        (Jsonb([{"source_key": r["source_key"], "record_key": r["record_key"],
                 "minimum_split_revision": r["required_revision"]} for r in unproven]), org_id, org_id),
    )
    return {(r["source_key"], r["record_key"]) for r in await cur.fetchall()}

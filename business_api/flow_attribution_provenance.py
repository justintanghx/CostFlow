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


async def project_import_successors(cur, job, records, org_id):
    """Return only records already settled by a later whole-directory import.

    A project import can finish between an ordinary split and its vendor or
    contract follow-up. Never rewrite its vendor generation with the older
    job's receipt. Verify the original ownership and the complete replacement
    chain, including the optional contract-authored revision of some siblings.
    """
    from .flow_projection_jobs import PROJECT_IDENTITY_POLICY
    from .project_publication_inputs import ProjectPublicationInputsChanged
    from .vendor_supplier_jobs import VENDOR_RECOGNITION_SCHEMA_VERSION

    if not records or not job.get("source_batch_id"):
        return {}
    await cur.execute(
        """with replacements as materialized (
            select old.request_scope->'source_records' owned,old.source_key import_key,
                   old.output_revision original_rev,original.revision import_rev,f.output_revision rev,
                   v.output_revision vendor_rev, c.output_revision contract_rev,
                   v.status vendor_state,c.status contract_state,
                   vp.flow_output_revision=fp.output_revision and cp.output_revision>0 as published,
                   case when successor.output_revision>f.output_revision then successor.output_revision end correction
            from business_compute_jobs old join business_mutations original using(audit_id,operation_id)
            join business_flow_projection_outputs prior on prior.output_revision=old.output_revision
              and (prior.source_key,prior.source_batch_id)=(old.source_key,old.source_batch_id)
            join business_compute_jobs f on f.output_revision>old.output_revision
              and f.job_type='rebuild_project_resolution' and f.status='succeeded'
              and f.cancel_requested_at is null and f.source_key='' and f.source_batch_id=''
              and f.request_scope='{"dependency_global":true}'::jsonb and f.project_ids='[]'::jsonb
              and f.output_detail->>'project_identity_policy'=%s
            join business_mutations m on (m.audit_id,m.operation_id)=(f.audit_id,f.operation_id)
              and m.operation='import' and m.entity_type='project_master' and m.entity_id='project_master'
            join business_flow_projection_outputs fp on fp.output_revision=f.output_revision
              and fp.source_key='' and fp.source_batch_id=''
            join business_compute_jobs v on (v.audit_id,v.operation_id)=(f.audit_id,f.operation_id)
              and v.job_type='rebuild_vendor_resolution' and v.cancel_requested_at is null
              and v.source_key='' and v.source_batch_id='' and v.project_ids=f.project_ids and v.request_scope=f.request_scope
            join business_compute_jobs c on (c.audit_id,c.operation_id)=(f.audit_id,f.operation_id)
              and c.job_type='recalculate_contract_rollups' and c.cancel_requested_at is null
              and c.source_key='' and c.source_batch_id='' and c.project_ids=f.project_ids and c.request_scope=f.request_scope
            left join business_vendor_resolution_outputs vp on vp.job_id=v.job_id and vp.output_revision=v.output_revision
              and vp.source_key='' and vp.source_batch_id='' and vp.job_type=v.job_type
            left join business_contract_rollup_outputs cp on cp.job_id=c.job_id and cp.output_revision=c.output_revision
              and cp.project_ids=c.project_ids and cp.job_type=c.job_type
            left join business_flow_projection_outputs successor on successor.source_key='' and successor.source_batch_id=''
              and successor.output_revision::text=c.output_detail#>>'{source_contract_attribution,flow_successor_revision}'
            where old.audit_id=%s and old.operation_id=%s and old.source_key=%s and old.source_batch_id=%s
              and old.job_type='rebuild_split_rows' and old.status='succeeded' and old.cancel_requested_at is null
              and original.operation='import' and original.entity_type='source_rows' and original.entity_id=old.source_key
              and original.payload->>'source_batch_id'=old.source_batch_id),
        candidates as materialized (
            select r.rev,r.correction,r.vendor_rev,r.contract_rev,r.vendor_state,r.contract_state,r.published,
                   s.org_id,s.source_key,s.record_key,s.source_batch_id,s.is_deleted,s.revision,
                   r.import_key,r.original_rev,r.import_rev
            from replacements r cross join lateral jsonb_to_recordset(r.owned) o(source_key text,record_key text)
            join unnest(%s::text[],%s::text[]) requested(source_key,record_key) using(source_key,record_key)
            join source_transactions s using(source_key,record_key)
            where s.org_id=%s),
        current_inputs as (
            select q.source_key,q.record_key,q.source_batch_id,q.org_id,q.vendor_rev,q.vendor_state,q.contract_state,
                   q.published,max(l.output_revision) flow_rev,
                   bool_and(not l.is_leaf or a.output_revision is not distinct from q.contract_rev
                     or (a.row_id is null and nullif(btrim(l.recognized_project_name),'') is null
                         and nullif(btrim(l.recognized_project_id),'') is null)) attributed
            from candidates q join business_flow_projection_leaf_rows l using(org_id,source_key,record_key)
            left join business_contract_attribution_rows a on (a.org_id,a.row_id)=(l.org_id,l.row_id)
            where q.is_deleted=0
            group by q.source_key,q.record_key,q.source_batch_id,q.org_id,q.rev,q.correction,
                     q.vendor_rev,q.contract_rev,q.vendor_state,q.contract_state,q.published
            having bool_or(l.is_leaf) and bool_and(l.source_batch_id is not distinct from q.source_batch_id
              and (l.output_revision=q.rev or l.output_revision is not distinct from q.correction)))
        select i.source_key,i.record_key,i.flow_rev,i.vendor_state,i.contract_state,
               i.published and i.attributed and vr.record_key is not null as settled
        from current_inputs i left join business_vendor_resolution_rows vr on
          (vr.org_id,vr.source_key,vr.record_key,vr.source_batch_id)=(i.org_id,i.source_key,i.record_key,i.source_batch_id)
          and vr.flow_output_revision=i.flow_rev and vr.output_revision=i.vendor_rev and vr.recognition_schema_version=%s
        union all
        -- A second full-file import can retire a peer selected by the first.
        -- Require its own audited split before the directory refresh and no
        -- surviving leaf, vendor or unpublished financial tombstone.
        select q.source_key,q.record_key,q.rev,q.vendor_state,q.contract_state,q.published
        from candidates q
        where q.is_deleted=1 and q.source_key=q.import_key and q.revision>q.import_rev
          and exists(select 1 from business_compute_jobs retired
              join business_mutations m using(audit_id,operation_id)
              join business_flow_projection_outputs o on o.output_revision=retired.output_revision
                and o.source_key=retired.source_key and o.source_batch_id=retired.source_batch_id
              where m.operation='import' and m.entity_type='source_rows' and m.entity_id=q.source_key
                and m.revision=q.revision and m.payload->>'source_batch_id'=retired.source_batch_id
                and retired.source_key=q.source_key and retired.job_type='rebuild_split_rows'
                and retired.status='succeeded' and retired.cancel_requested_at is null
                and retired.output_revision>q.original_rev and retired.output_revision<q.rev
                and retired.request_scope->'source_records' @> jsonb_build_array(jsonb_build_object(
                    'source_key',q.source_key,'record_key',q.record_key)))
          and not exists(select 1 from business_flow_projection_leaf_rows l
              where (l.org_id,l.source_key,l.record_key)=(q.org_id,q.source_key,q.record_key))
          and not exists(select 1 from business_vendor_resolution_rows v
              where (v.org_id,v.source_key,v.record_key)=(q.org_id,q.source_key,q.record_key))
          and not exists(select 1 from business_flow_leaf_financial_fingerprints b
              where (b.org_id,b.source_key,b.record_key)=(q.org_id,q.source_key,q.record_key))""",
        (PROJECT_IDENTITY_POLICY,job["audit_id"],job["operation_id"],job["source_key"],job["source_batch_id"],
         [r[0] for r in records],[r[1] for r in records],org_id,VENDOR_RECOGNITION_SCHEMA_VERSION),
    )
    completed = {}
    for row in await cur.fetchall():
        states = {row["vendor_state"], row["contract_state"]}
        if states == {"succeeded"} and row["settled"]:
            completed[(row["source_key"], row["record_key"])] = row["flow_rev"]
        elif states & {"queued", "leased", "running", "failed"} and not states & {"dead", "cancelled"}:
            raise ProjectPublicationInputsChanged("waiting for project import attribution")
    return completed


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

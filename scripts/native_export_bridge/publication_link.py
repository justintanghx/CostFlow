"""Read-only eager publication identity link. NOT an HTTP/export verifier.

Caller owns an authenticated, fixed-target read-only repeatable-read connection.
No connection creation, transaction changes, GETs, queue admission or services.
The stored facts hash can be v3 while HTTP negotiates v2: never compare them here.
This prototype covers ONLY the eager evidence subset. Deferred publication is a
supported product mode whose distinct input-seal/target chain is not implemented
by this verifier; rejection here is not a business restriction on that mode.
"""
import re

from contract_transition_readback import (
    TRANSACTION,
    fixed_statement_package,
    read_receipt,
    validate_identity,
)

LINK_SQL = """select j.job_id,j.audit_id,j.operation_id,j.diagnostics_id,j.status,j.job_type,
 j.output_revision as job_revision,j.request_scope,
 o.output_revision,o.job_id as output_job_id,o.content_hash as financial_output_hash,
 o.storage_schema,o.content_hash_schema,
 (select max(output_revision) from public.business_project_rollup_outputs) as latest_revision,
 (select revision from public.business_projection_revisions where projection_key='project_rollup') as pointer_revision,
 p.financial_revision,p.input_hash,p.presentation_hash,
 v.content_hash as financial_version_hash,v.values->>'financial_output_revision' as values_revision,
 fh.financial_revision as financial_head_revision,
 h.revision as facts_revision,h.manifest as analysis_manifest,
 s.content_hash as stored_facts_hash,s.manifest as snapshot_manifest,s.contract_version,
 octet_length(s.payload_gzip) as stored_bytes
 from public.business_compute_jobs j
 join public.business_project_rollup_outputs o on o.job_id=j.job_id and o.output_revision=j.output_revision
 join public.business_project_financial_publications p on p.output_revision=o.output_revision and p.org_id=%s and p.project_id='S0047'
 join public.business_project_financial_versions v on v.org_id=p.org_id and v.project_id=p.project_id and v.financial_revision=p.financial_revision
 join public.business_project_financial_heads fh on fh.org_id=p.org_id and fh.project_id=p.project_id
 join public.business_project_analysis_heads h on h.org_id=p.org_id and h.project_id=p.project_id
 join public.business_project_runtime_snapshots s on s.org_id=h.org_id and s.project_id=h.project_id
 and s.revision=h.revision and s.content_hash=h.manifest#>>'{facts,content_hash}' and s.view_key='project_facts'
 where j.job_id=%s"""

def require(value):
    if not value:
        raise ValueError('Eager publication database link rejected')

def digest(value):
    return isinstance(value,str) and re.fullmatch('[0-9a-f]{64}',value) is not None

def _job(receipt):
    jobs=[j for j in receipt['jobs'] if j['job_type']=='recalculate_project_rollups']
    require(len(jobs)==1)
    return jobs[0]['job_id']

def statement_package(identity, receipt):
    """Fixed statements/parameter allowlist for a separately owned transport."""
    statements,parameters=fixed_statement_package(identity)
    return [TRANSACTION,*statements,LINK_SQL],[*parameters,(identity['org_id'],_job(receipt))]

def validate_eager_row(identity, receipt, row):
    """Pure structural link check; inputs must come from read_eager_publication_link."""
    validate_identity(identity)
    require(receipt['run_id']==identity['run_id'] and receipt['rebuild_id']==identity['rebuild_id'])
    expected=receipt['receipt']
    job=_job(receipt)
    require(row['job_id']==row['output_job_id']==job and row['status']=='succeeded'
            and row['job_type']=='recalculate_project_rollups')
    require(all(row[k]==expected[k] for k in ('audit_id','operation_id','diagnostics_id')))
    scope=row['request_scope']
    require(type(scope) is dict and 'publication_mode' not in scope)
    require(row['storage_schema']=='project_versions.v1' and row['content_hash_schema']=='project_refs.v1')
    rev=row['output_revision']
    require(type(rev) is int and rev>0)
    require(all(type(row[k]) is int and row[k]==rev for k in
        ('job_revision','latest_revision','pointer_revision','facts_revision')))
    fr=row['financial_revision']
    require(type(fr) is int and 0<fr<=rev and row['financial_head_revision']==fr and row['values_revision']==str(fr))
    # Eager publications have no deferred input seal; don't silently certify the other path.
    require(row['input_hash'] is None)
    require(all(digest(row[k]) for k in ('financial_output_hash','financial_version_hash','stored_facts_hash','presentation_hash')))
    m,s=row['analysis_manifest'],row['snapshot_manifest']
    require(type(m) is dict and type(s) is dict and 'target_key' not in m and 'input_hash' not in m)
    require(m.get('facts',{}).get('content_hash')==row['stored_facts_hash'])
    count=m['facts'].get('row_count')
    require(type(count) is int and count>0 and s.get('total_count')==count)
    require(s.get('projection_revision')==str(rev) and s.get('state')=='ready' and s.get('missing_requirements')==[])
    require(s.get('schema_version') in ('project_facts.v2','project_facts.v3'))
    require(isinstance(row['contract_version'],str) and bool(row['contract_version'])
            and s.get('presentation_contract_version')==row['contract_version'])
    require(type(row['stored_bytes']) is int and row['stored_bytes']>0)
    return {'schema':'contract_eager_db_link.v1','scope':'db_link_only_not_http_or_export',
        'evidence_subset':'eager_only_deferred_verifier_not_implemented',
        'run_id':identity['run_id'],'rebuild_id':identity['rebuild_id'],'project_id':'S0047',
        'job_id':job,'output_revision':rev,'financial_revision':fr,
        'stored_facts_schema':s['schema_version'],'stored_facts_hash':row['stored_facts_hash'],
        'financial_output_hash':row['financial_output_hash'],'financial_version_hash':row['financial_version_hash'],
        'export_verified':False,'http_payload_verified':False}

def read_eager_publication_link(connection, identity, expected_receipt):
    """Re-read original receipt and link in SAME existing RO/RR transaction.

expected_receipt is the original read_receipt return object, not just its nested receipt.
This does not prove that a different connection/HTTP response used this DB snapshot.
"""
    validate_identity(identity)
    require(connection.execute(TRANSACTION).fetchall()==[{'readonly':'on','isolation':'repeatable read'}])
    require(expected_receipt['run_id']==identity['run_id'] and expected_receipt['rebuild_id']==identity['rebuild_id'])
    require(digest(expected_receipt['source_hash']))
    expected={**expected_receipt['receipt'],'source_hash':expected_receipt['source_hash']}
    receipt=read_receipt(connection,identity,expected,require_completed=True)
    rows=connection.execute(LINK_SQL,(identity['org_id'],_job(receipt))).fetchall()
    require(len(rows)==1)
    return validate_eager_row(identity,receipt,rows[0])

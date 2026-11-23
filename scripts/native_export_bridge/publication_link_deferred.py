"""Deferred DB linkage only. Never admits jobs or certifies HTTP/XLSX output.

Use a separately authenticated fixed-target RO/RR connection. All low-level
readers are from the frozen candidate; no ordinary provider/HTTP GET is called.
"""
import gzip
import io

from contract_transition_readback import TRANSACTION, read_receipt, validate_identity
from publication_link import LINK_SQL, _job, digest

from business_api.deferred_project_publication import read_project_input_status, target_for_status
from business_api.project_runtime_outputs import read_project_runtime
from business_api.runtime_snapshot_transfer import PAYLOAD_GZIP_KEY
from costflow.services.project_facts import decode_project_facts

MAX_COMPRESSED=16*1024*1024
MAX_JSON=64*1024*1024

def require(ok):
    if not ok:
        raise ValueError('Deferred publication database link rejected')

def validate_deferred_row(identity, receipt, row, status):
    """Pure link validation. status must be computed by the frozen DB reader."""
    validate_identity(identity)
    require(receipt['run_id']==identity['run_id'] and receipt['rebuild_id']==identity['rebuild_id'])
    require(row['job_id']==row['output_job_id']==_job(receipt))
    require(row['status']=='succeeded' and row['job_type']=='recalculate_project_rollups')
    require(all(row[k]==receipt['receipt'][k] for k in ('audit_id','operation_id','diagnostics_id')))
    require(type(row['request_scope']) is dict and row['request_scope'].get('publication_mode')=='deferred_v1')
    require(row['storage_schema']=='project_versions.v1' and row['content_hash_schema']=='project_refs.v1')
    revision=row['output_revision']
    require(type(revision) is int and revision>0)
    require(all(type(row[k]) is int and row[k]==revision for k in ('job_revision','latest_revision','pointer_revision')))
    financial=row['financial_revision']
    require(type(financial) is int and 0<financial<=revision and row['financial_head_revision']==financial
            and row['values_revision']==str(financial))
    require(all(digest(row[k]) for k in ('input_hash','presentation_hash','financial_output_hash','financial_version_hash','stored_facts_hash')))
    require(status['state']=='ready' and status['financial_revision']==revision
            and status['input_hash']==row['input_hash']
            and status['financial_values']['financial_output_revision']==financial)
    target=target_for_status(org_id=identity['org_id'],project_id='S0047',status=status)
    manifest,snapshot=row['analysis_manifest'],row['snapshot_manifest']
    require(manifest.get('target_key')==target and manifest.get('input_hash')==row['input_hash'])
    require(manifest.get('display_revision',0)==status.get('display_revision',0))
    facts_revision=row['facts_revision']
    # Matching immutable target may reuse a prior fact head. Never assert == latest.
    require(type(facts_revision) is int and 0<facts_revision<=revision)
    require(manifest['facts']['content_hash']==row['stored_facts_hash'])
    count=manifest['facts']['row_count']
    require(type(count) is int and count>0 and snapshot['total_count']==count)
    require(snapshot['projection_revision']==str(facts_revision) and snapshot['state']=='ready'
            and snapshot['missing_requirements']==[])
    require(snapshot['schema_version'] in ('project_facts.v2','project_facts.v3')
            and snapshot['presentation_contract_version']==row['contract_version'])
    require(type(row['stored_bytes']) is int and 0<row['stored_bytes']<=MAX_COMPRESSED)
    return target

def read_deferred_publication_link(connection, identity, expected_receipt):
    """Return DB proof, not payload or HTTP/export success. Missing target fails.

Low-level status reader checks actual dependency revisions and terminal coverage.
Transport must allow its reviewed fixed-source SELECTs, not arbitrary user SQL.
No transaction is opened/changed here; subsequent HTTP requires new fences.
"""
    validate_identity(identity)
    require(connection.execute(TRANSACTION).fetchall()==[{'readonly':'on','isolation':'repeatable read'}])
    require(expected_receipt['run_id']==identity['run_id'] and expected_receipt['rebuild_id']==identity['rebuild_id']
            and digest(expected_receipt['source_hash']))
    receipt=read_receipt(connection,identity,{**expected_receipt['receipt'],'source_hash':expected_receipt['source_hash']},require_completed=True)
    def fetchall(query,params):return connection.execute(query,params).fetchall()
    rows=fetchall(LINK_SQL,(identity['org_id'],_job(receipt)))
    require(len(rows)==1)
    row=rows[0]
    status=read_project_input_status(fetchall,org_id=identity['org_id'],project_id='S0047')
    target=validate_deferred_row(identity,receipt,row,status)
    metadata,stored_hash,revision,_=read_project_runtime(fetchall,org_id=identity['org_id'],project_id='S0047',
        view_key='project_facts',metadata_only=False,encoded=True,expected_hash=row['stored_facts_hash'],input_target=target)
    require(stored_hash==row['stored_facts_hash'] and revision==str(row['facts_revision']))
    compressed=metadata[PAYLOAD_GZIP_KEY]
    require(type(compressed) is bytes and len(compressed)==row['stored_bytes'] and len(compressed)<=MAX_COMPRESSED)
    with gzip.GzipFile(fileobj=io.BytesIO(compressed)) as stream:
        raw=stream.read(MAX_JSON+1)
    require(len(raw)<=MAX_JSON)
    facts,_,_=decode_project_facts(raw,expected_hash=stored_hash,expected_org_id=identity['org_id'],expected_project_id='S0047')
    require(facts['revision']==str(row['facts_revision']) and facts['schema_version']==row['snapshot_manifest']['schema_version']
            and len(facts['leaves'])==row['snapshot_manifest']['total_count'])
    financial_rows=facts['scope']['project_financial_rows']
    require(len(financial_rows)==1 and financial_rows[0]['project_id']=='S0047'
            and financial_rows[0]['values']['financial_output_revision']==row['financial_revision'])
    return {'schema':'contract_deferred_db_link.v1','scope':'db_link_only_not_http_or_export',
        'run_id':identity['run_id'],'rebuild_id':identity['rebuild_id'],'project_id':'S0047','job_id':row['job_id'],
        'output_revision':row['output_revision'],'financial_revision':row['financial_revision'],
        'facts_revision':row['facts_revision'],'target_reused':row['facts_revision']<row['output_revision'],
        'target_key':target,'input_hash':row['input_hash'],'stored_facts_hash':stored_hash,
        'stored_facts_schema':facts['schema_version'],'stored_payload_verified':True,
        'financial_output_hash':row['financial_output_hash'],'financial_version_hash':row['financial_version_hash'],
        'http_payload_verified':False,'export_verified':False}

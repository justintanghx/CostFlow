"""Join controller-owned DB publication fence to authenticated captured views.
Facts bytes are independently checked. Summary revision is bound, but independent
summary content derivation/preferences remain separate obligations.
"""
import json
from dataclasses import asdict

from export_packet import require
from facts_wire_link import verify_facts_wire_from_stored


def bind_capture_to_publication(*, before, after, captured, stored_gzip, stored_row_count, identity):
    require(before==after and before['scope']=='db_link_only_not_http_or_export')
    require(before['schema'] in {'contract_eager_db_link.v1','contract_deferred_db_link.v1'})
    require(before['run_id']==identity['run_id'] and before['rebuild_id']==identity['rebuild_id']
        and identity['org_id']=='local' and before['project_id']=='S0047')
    require(set(captured)=={'project_facts','cost_summary'})
    facts_manifest,facts=captured['project_facts']
    summary_manifest,summary=captured['cost_summary']
    facts_manifest=json.loads(json.dumps(asdict(facts_manifest)))
    summary_manifest=json.loads(json.dumps(asdict(summary_manifest)))
    revision=before.get('facts_revision',before['output_revision'])
    facts_proof=verify_facts_wire_from_stored(stored_gzip=stored_gzip,
        stored_hash=before['stored_facts_hash'],stored_revision=revision,payload=facts,
        manifest=facts_manifest,account_id=identity['user_id'],stored_row_count=stored_row_count)
    from costflow.services.cloud_runtime import canonical_snapshot_content_hash
    summary_revision='cost_summary:'+str(before['output_revision'])
    require(summary_manifest['scope']=={'account_id':identity['user_id'],'org_id':'local',
        'project_id':'S0047','view_key':'cost_summary','project_ids':[]})
    require(summary_manifest['revision']==summary_revision and summary['projection_revision']==summary_revision)
    require(summary_manifest['state']=='ready' and not summary_manifest.get('next_cursor')
        and not summary_manifest.get('missing_requirements'))
    require(summary['view_key']=='cost_summary' and summary['state']=='ready'
        and summary['complete'] is True and len(summary['rows'])==1)
    require(canonical_snapshot_content_hash(summary)==summary_manifest['content_hash'])
    values=summary['rows'][0]['values']
    require(values['summary_project_id']=='S0047'
        and type(values['financial_output_revision']) is int
        and values['financial_output_revision']==before['financial_revision'])
    return {'scope':'publication_to_facts_and_summary_revision_not_full_export',
        'run_id':identity['run_id'],'rebuild_id':identity['rebuild_id'],
        'facts':facts_proof,'summary_revision':summary_revision,
        'summary_content_hash':summary_manifest['content_hash'],
        'summary_content_independently_derived':False,'preferences_verified':False,'export_verified':False}


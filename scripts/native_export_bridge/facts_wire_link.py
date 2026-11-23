"""Independently verify stored facts -> authenticated HTTP wire facts identity.
Not proof of preferences, summary, publication receipt, or XLSX by itself.
"""
import gzip
import io

from export_packet import require

MAX_STORED=16*1024*1024
MAX_EXPANDED=32*1024*1024


def bounded_json_bytes(raw):
    require(type(raw) is bytes and 0<len(raw)<=MAX_STORED)
    with gzip.GzipFile(fileobj=io.BytesIO(raw),mode='rb') as stream:
        expanded=stream.read(MAX_EXPANDED+1)
        require(len(expanded)<=MAX_EXPANDED and stream.read(1)==b'')
    return expanded


def verify_facts_wire_from_stored(*, stored_gzip, stored_hash, stored_revision,
                                  payload, manifest, account_id, stored_row_count):
    from business_api.runtime_snapshot_transfer import encode_project_facts
    from costflow.services.project_facts import (
        decode_project_facts,
        project_facts_content_hash,
        project_facts_v2,
    )
    require(type(stored_revision) is int and stored_revision>0)
    require(type(account_id) is str and bool(account_id))
    require(type(stored_row_count) is int and stored_row_count>0)
    require(type(manifest.get('total_count')) is int and manifest['total_count']==stored_row_count)
    facts,_,_=decode_project_facts(bounded_json_bytes(stored_gzip),expected_hash=stored_hash,
        expected_org_id='local',expected_project_id='S0047')
    require(type(facts['revision']) in (str,int) and str(facts['revision'])==str(stored_revision))
    scope=manifest['scope']
    require(scope=={'account_id':account_id,'org_id':'local','project_id':'S0047','view_key':'project_facts','project_ids':[]})
    require(manifest['revision']==str(stored_revision) and manifest['state']=='ready'
        and not manifest.get('next_cursor') and not manifest.get('missing_requirements'))
    require(payload['org_id']=='local' and payload['project_id']=='S0047'
        and type(payload['revision']) in (str,int) and str(payload['revision'])==str(stored_revision))
    require(stored_row_count==len(facts['leaves']))
    from costflow.services.runtime_presentation import PRESENTATION_CONTRACT_VERSION
    require(manifest['presentation_contract_version']==PRESENTATION_CONTRACT_VERSION)
    wire_schema=payload['schema_version']
    if facts['schema_version']=='project_facts.v3' and wire_schema=='project_facts.v2':
        expected=project_facts_v2(facts)
    else:
        require(wire_schema==facts['schema_version'] and wire_schema in {'project_facts.v2','project_facts.v3'})
        expected=facts
    _,converted_hash=encode_project_facts(expected)
    actual_hash=project_facts_content_hash(payload)
    require(actual_hash==converted_hash==manifest['content_hash'])
    return {'schema':'contract_stored_facts_wire_link.v1',
        'scope':'stored_to_wire_facts_only_not_preferences_summary_or_export',
        'stored_schema':facts['schema_version'],'wire_schema':wire_schema,
        'stored_hash':stored_hash,'wire_hash':actual_hash,'revision':str(stored_revision),
        'preferences_verified':False,'summary_verified':False,'export_verified':False}




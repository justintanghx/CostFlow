"""Conservative server-recomputable export input identity, without Qt.
Only envelope generation/transport metadata is omitted. Every row, value,
formatting/layout field and presentation preference is retained. Hidden-value
revision changes may conservatively reject equality; there is no broad recursive
'revision stripping' or fallback from mismatch to eight-value equality.
"""
import hashlib
import json

from export_packet import require


def export_project_names(packet):
    """Navigation labels are authority-bearing input, never historical fixtures."""
    project_id=packet['binding']['project_id']
    require(project_id == 'S0047' and packet['facts']['project_id'] == project_id)
    rows=packet['summary']['rows']
    require(type(rows) is list and len(rows)==1)
    values=rows[0]['values']
    require(values['summary_project_id']==project_id)
    name=values.get('summary_project_name')
    require(type(name) is str and bool(name.strip()) and len(name)<=1024)
    require(not any(ord(ch)<32 or ord(ch)==127 for ch in name))
    return {project_id:name}


def normalized_export_input(packet):
    from costflow.services.cloud_runtime import canonical_snapshot_content_hash
    from costflow.services.project_fact_snapshot import materialize_project_view
    from costflow.services.project_facts import project_facts_content_hash
    f=packet['facts']
    s=packet['summary']
    require(project_facts_content_hash(f)==packet['facts_hash'])
    require(canonical_snapshot_content_hash(s)==packet['summary_hash'])
    require(f['org_id']=='local' and f['project_id']=='S0047')
    views={'cost_summary':s}
    for key in ('cost_summary_detail','cost_code'):
        views[key]=materialize_project_view(f,key,expected_hash=packet['facts_hash'],
            expected_org_id='local',expected_project_id='S0047')
    inputs={}
    for key,v in views.items():
        require(v['state']=='ready' and v.get('complete') is True and not v.get('missing_requirements'))
        # Retain all row contents, including non-display authority, rather than
        # guessing that a field cannot influence formatter or visible context.
        inputs[key]={k:v[k] for k in ('view_key','presentation_contract_version','state',
            'missing_requirements','total_count','complete','rows','presentation') if k in v}
        if 'preferences' in v:
            inputs[key]['preferences']=v['preferences']
    return {'schema':'costflow.native_export_input.v1','org_id':'local','project_id':'S0047','project_names':export_project_names(packet),'views':inputs}

def export_input_hash(packet):
    raw=json.dumps(normalized_export_input(packet),sort_keys=True,ensure_ascii=False,separators=(',',':'),allow_nan=False).encode()
    return hashlib.sha256(raw).hexdigest()

def require_qualified_input(packet,qualification,*,client_source_hash):
    # qualification must be read by the original controller from its already
    # hash-bound reviewed document, never from an export response.
    require(qualification['schema']=='costflow.native_export_qualified_input.v1')
    require(qualification['client_source_hash']==client_source_hash)
    actual=export_input_hash(packet)
    require(actual==qualification['normalized_input_sha256'])
    return actual

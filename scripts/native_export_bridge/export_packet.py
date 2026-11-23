"""Bounded non-secret capture packet for the source-client export rehearsal.
No API/production invocation and no release-success flag is provided here.
"""
import hashlib
import json
import re
import uuid
from pathlib import Path

MAX_PACKET = 16 * 1024 * 1024
MAX_XLSX = 32 * 1024 * 1024
MAX_META = 64 * 1024
MAGIC = b'CFEXPORT1\n'
FINANCIAL_KEYS = ('summary_budget_amount', 'summary_dynamic_cost', 'summary_incurred_cost',
    'summary_paid_amount', 'summary_pending_cost', 'summary_remaining_payment',
    'summary_budget_overrun', 'summary_budget_surplus')

def require(ok):
    if not ok:
        raise ValueError('Export binding rejected')

ISOLATED_PROTOCOL = 'costflow.native_export_duplex.v1'
LIVE_PROTOCOL = 'costflow.native_export_duplex.live.v1'

def protocol_scope(protocol):
    require(type(protocol) is str and protocol in (ISOLATED_PROTOCOL,LIVE_PROTOCOL))
    return 'isolated_rehearsal' if protocol==ISOLATED_PROTOCOL else 'live_post_transition'

def digest(raw):
    return hashlib.sha256(raw).hexdigest()

def _unique(pairs):
    result = {}
    for key, value in pairs:
        require(key not in result)
        result[key] = value
    return result

def decode(raw):
    return json.loads(raw, object_pairs_hook=_unique, parse_constant=lambda _: require(False))

def validate_packet(path):
    path = Path(path)
    require(path.stat().st_size <= MAX_PACKET)
    raw = path.read_bytes()
    require(len(raw) <= MAX_PACKET)
    p = decode(raw)
    require(type(p) is dict and set(p) == {'schema', 'capture_scope', 'binding', 'facts', 'facts_hash', 'summary', 'summary_hash','manifests'})
    require(p['schema'] == 'costflow.native_export_capture.v1')
    require(p['capture_scope'] in {'isolated_rehearsal', 'live_post_transition'})
    b = p['binding']
    require(type(b) is dict and set(b) == {'run_id', 'rebuild_id', 'candidate_image', 'nonce', 'org_id', 'project_id', 'client_source_hash','protocol','deadline'})
    require(p['capture_scope']==protocol_scope(b['protocol']))
    from datetime import datetime
    require(datetime.fromisoformat(b['deadline']).tzinfo is not None)
    require(str(uuid.UUID(b['run_id'])) == b['run_id'])
    require(b['org_id'] == 'local' and b['project_id'] == 'S0047')
    require(all(isinstance(b[k],str) and re.fullmatch('[0-9a-f]{64}',b[k]) for k in ('rebuild_id','nonce','client_source_hash')))
    require(re.fullmatch('sha256:[0-9a-f]{64}',b['candidate_image']))
    from costflow.services.cloud_runtime import canonical_snapshot_content_hash
    from costflow.services.project_facts import project_facts_content_hash
    f, s = p['facts'], p['summary']
    require(set(p['manifests'])=={'project_facts','cost_summary'})
    from costflow.services.cloud_runtime import (
        CloudScope,
        SnapshotEnvelope,
        SnapshotManifest,
        _verify_snapshot,
    )
    for key,payload in (('project_facts',f),('cost_summary',s)):
        m=dict(p['manifests'][key])
        scope=dict(m.pop('scope'))
        scope['project_ids']=tuple(scope.get('project_ids',()))
        require(scope['org_id']=='local' and scope['project_id']=='S0047' and scope['view_key']==key)
        m['missing_requirements']=tuple(m.get('missing_requirements',()))
        manifest=SnapshotManifest(scope=CloudScope(**scope),**m)
        require(manifest.state=='ready' and not manifest.next_cursor and not manifest.missing_requirements)
        _verify_snapshot(SnapshotEnvelope(manifest,payload),expected=manifest)
    require(f['org_id'] == b['org_id'] and f['project_id'] == b['project_id'])
    require(project_facts_content_hash(f) == p['facts_hash'])
    require(canonical_snapshot_content_hash(s) == p['summary_hash'])
    require(s['view_key']=='cost_summary' and s['state']=='ready' and len(s['rows'])==1)
    require(s['rows'][0]['values']['summary_project_id']==b['project_id'])
    require(not (s.get('paging') or {}).get('has_more') and not (s.get('paging') or {}).get('next_cursor'))
    ids=[row['row_id'] for row in f['leaves']]
    require(len(ids)==len(set(ids)) and bool(ids))
    require(all(key in s['rows'][0]['values'] for key in FINANCIAL_KEYS))
    return p

def source_hash(root):
    root=Path(root)
    paths=[root/'CostFlow.py',root/'tests/conftest.py',root/'tests/test_cloud_runtime.py']
    paths += sorted((root/'costflow').rglob('*.py'))
    h=hashlib.sha256()
    for p in paths:
        h.update(p.relative_to(root).as_posix().encode()+b'\0'+bytes.fromhex(digest(p.read_bytes())))
    for name in ("export_packet.py", "test_live_capture_export.py", "preflight_protocol.py", "probe_worker.py", "duplex_client.py", "export_capture_protocol.py", "export_input_identity.py", "verify_summary_bytes.py"):
        p=Path(__file__).parent/name
        h.update(name.encode()+b"\0"+bytes.fromhex(digest(p.read_bytes())))
    return h.hexdigest()

def read_exact(stream, n):
    require(type(n) is int and n>=0)
    blocks=[]
    while n:
        block=stream.read(min(n,65536))
        require(isinstance(block,bytes) and 0<len(block)<=n)
        blocks.append(block)
        n-=len(block)
    return b''.join(blocks)

def encode_return(binding, workbook):
    require(isinstance(workbook,bytes) and 0<len(workbook)<=MAX_XLSX)
    meta=json.dumps({'binding':binding,'xlsx_bytes':len(workbook),'xlsx_sha256':digest(workbook)},sort_keys=True,separators=(',',':')).encode()
    require(len(meta)<=MAX_META)
    return MAGIC+len(meta).to_bytes(4,'big')+meta+workbook

def read_return(stream, expected_binding):
    # Reads exactly one suffix frame; never consumes a following frame or EOF.
    require(read_exact(stream,len(MAGIC))==MAGIC)
    size=int.from_bytes(read_exact(stream,4),'big')
    require(0<size<=MAX_META)
    meta=decode(read_exact(stream,size))
    require(type(meta) is dict and set(meta)=={'binding','xlsx_bytes','xlsx_sha256'})
    require(meta['binding']==expected_binding)
    size=meta['xlsx_bytes']
    require(type(size) is int and 0<size<=MAX_XLSX)
    workbook=read_exact(stream,size)
    require(digest(workbook)==meta['xlsx_sha256'])
    return workbook


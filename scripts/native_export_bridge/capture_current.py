"""Read-only bounded capture inside the already pinned candidate API container.
Prototype: no invocation from production controller; real HTTP integration pending.
"""
import json
from urllib.parse import urlencode

from export_packet import MAX_PACKET, require

HTTP_CAPTURE = r'''
import http.client,json,sys
try:
 p=json.loads(sys.stdin.buffer.read(32769))
 c=http.client.HTTPConnection('127.0.0.1',8080,timeout=p['timeout'])
 c.request('GET',p['path'],headers=p['headers'])
 r=c.getresponse();raw=r.read(16777217)
 if r.status!=200 or len(raw)>16777216:raise ValueError()
 v=json.loads(raw)
 # Fixed runtime endpoint only. Never forward headers or error bodies.
 print(json.dumps(v,separators=(',',':')))
 c.close()
except BaseException:
 print('{"capture_error":true}');sys.exit(1)
'''

def capture_current(api):
    """Use two complete immutable-view reads and a second manifest fence.

    This fixed 975 export scope does not qualify all-project XLSX exports.
    No credential appears in argv, stdout, file, or the returned packet.
    """
    from costflow.services.cloud_runtime import (
        CloudScope,
        SnapshotEnvelope,
        _manifest_from_payload,
        _validate_snapshot_response_scope,
        _verify_snapshot,
    )
    from costflow.services.runtime_presentation import PRESENTATION_CONTRACT_VERSION
    who=api.identity
    api.authenticate()
    cid=api._target()
    def get(view, manifest=False):
        require(api._target()==cid)
        remaining=int((api.io.deadline-api.io.clock()).total_seconds())-2
        require(remaining>0)
        timeout=min(60,remaining)
        route='/runtime/snapshots'+('/manifest' if manifest else '')
        path=route+'?'+urlencode({'scope_key':'S0047','view_key':view})
        p={'path':path,'timeout':timeout,'headers':{'Authorization':'Bearer '+who.bearer,
            'X-CostFlow-Actor-Session-Id':who.actor_session_id,
            'X-CostFlow-Client-Version':'2.4.27',
            'X-CostFlow-Project-Facts':'project_facts.v2',
            'X-CostFlow-Presentation-Contract':PRESENTATION_CONTRACT_VERSION}}
        try:
            raw=api.io.run([api.io.cfg.get('docker_executable','docker'),'exec','-i',cid,
                'python','-c',HTTP_CAPTURE],input=json.dumps(p).encode(),timeout=timeout+1)
            require(len(raw)<=MAX_PACKET)
            value=json.loads(raw)
            require(type(value) is dict and 'capture_error' not in value)
        except BaseException:
            raise RuntimeError('Native export capture failed; no retry or production success implied') from None
        require(api._target()==cid)
        return value
    result={}
    for view in ('project_facts','cost_summary'):
        scope=CloudScope(account_id=who.user_id,org_id=who.org_id,project_id='S0047',view_key=view)
        raw=get(view)
        _validate_snapshot_response_scope(raw,scope)
        manifest=_manifest_from_payload(scope,raw.get('manifest') or raw)
        require(manifest.state=='ready' and not manifest.next_cursor and not manifest.missing_requirements)
        _verify_snapshot(SnapshotEnvelope(manifest,raw['payload']),expected=manifest)
        result[view]=(manifest,raw['payload'])
    for view,(original,_payload) in result.items():
        raw=get(view,True)
        require(raw.get('scope_key')=='S0047')
        selected=next((x for x in raw.get('projections',[]) if x.get('view_key')==view),raw)
        current=_manifest_from_payload(original.scope,selected)
        require(current==original)
    return result

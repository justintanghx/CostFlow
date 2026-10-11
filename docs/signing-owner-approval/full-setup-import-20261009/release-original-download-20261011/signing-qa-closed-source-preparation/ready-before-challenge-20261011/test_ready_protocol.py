"""Inert exact-run protocol tests. No network, dispatch, native code or owner grants."""
import copy
import hashlib
import importlib.util
import io
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
import zipfile

import pytest
import yaml

ROOT = Path(__file__).parent
BRIDGE = ROOT / 'candidate/scripts/qa/exact-run/exact_run_delivery.py'
spec = importlib.util.spec_from_file_location('closed_ready_bridge', BRIDGE)
b = importlib.util.module_from_spec(spec)
spec.loader.exec_module(b)


class Harness:
    def __init__(self, tmp):
        self.t = 1.0
        self.start = datetime(2026, 10, 11, tzinfo=UTC)
        self.tmp = tmp
        self.qa = tmp / 'qa'; self.issuer = tmp / 'issuer'
        self.qa.mkdir(); self.issuer.mkdir()
        self.config = {'schema': 'costflow.qa_exact_run_receiver_pin.v2', 'controller_source': b.CONTROLLER,
                       'delivery_code_sha256': b.digest(BRIDGE.read_bytes()), 'qa_job_name': 'completed_package_qa',
                       'delivery_issue_number': 7}
        for key, commit, path, job in [('qa_pin', '2', b.QA_WORKFLOW, 'completed_package_qa'),
                                     ('issuer_pin', '3', b.ISSUER_WORKFLOW, 'exact_run_approvals')]:
            self.config[key] = {'repository': b.REPOSITORY, 'commit': commit * 40,
                                'ref': 'refs/tags/test-' + commit, 'workflow_path': path,
                                'workflow_sha256': commit * 64, 'job_name': job}
        self.qenv = self.env('qa_pin', '11', 'Windows')
        self.qenv.update(BATCH_STARTED_UTC=self.stamp(), OWNER_BATCH_SHA256='a'*64,
                         CURRENT_INPUT_SHA256='b'*64, DERIVED_PROFILE_SHA256='c'*64)
        self.ienv = self.env('issuer_pin', '22', 'Linux')
        self.ienv.update(QA_RUN_ID='11', OWNER_BATCH_SHA256='a'*64)
        self.runs = {}; self.jobs = {}; self.artifacts = {}; self.archives = {}; self.comments = []
        for key, rid in [('qa_pin', 11), ('issuer_pin', 22)]:
            pin = self.config[key]
            self.runs[rid] = {'id':rid,'run_attempt':1,'event':'workflow_dispatch','head_sha':pin['commit'],
                'head_branch':pin['ref'].removeprefix('refs/tags/'),'path':pin['workflow_path'],
                'repository':{'full_name':b.REPOSITORY}, 'head_repository':{'full_name':b.REPOSITORY,'fork':False},
                'actor':{'login':b.OWNER},'triggering_actor':{'login':b.OWNER},'status':'in_progress','conclusion':None,
                'display_title':b.issuer_title('11','a'*64) if rid==22 else 'QA'}
            self.jobs[rid] = {'id':rid+100,'run_id':rid,'name':pin['job_name'],'status':'in_progress',
                              'conclusion':None,'started_at':self.start.isoformat().replace('+00:00','Z')}
        self.calls = []
        http = SimpleNamespace(_bounded_io=lambda fn,deadline,**kw: fn(max(.001,deadline-self.clock())),
            _read=lambda response,size,deadline: self.read(response,size,deadline),
            _remaining=lambda deadline:b.limit(deadline,self.clock),_close=lambda response:None,
            HttpTransport=lambda:self)
        qa = SimpleNamespace(_payload_zip_members=lambda archive,names,cap:{x.filename:x for x in archive.infolist()
                                                                          if x.filename in names})
        trustroot = tmp/'trust';trustroot.mkdir()
        outerroot = tmp/'outer';(outerroot/'scripts').mkdir(parents=True)
        self.trust = SimpleNamespace(account_sid=lambda:'S-1-5-21-123',ROOT=trustroot,TEMPLATE='qa.json',LIMITS={})
        self.outer = SimpleNamespace(literal=lambda path:None,ROOT=outerroot,LIMITS={},PUBLIC_ROOT_SHA256='d'*64)
        self.modules = (http,qa,self.trust,self.outer)
        self.kw = {'transport':self,'clock':self.clock,'now':self.now,'pause':self.pause}

    def env(self,key,rid,os):
        pin=self.config[key]
        return {'GITHUB_ACTIONS':'true','RUNNER_ENVIRONMENT':'github-hosted','RUNNER_OS':os,
                'GITHUB_REPOSITORY':b.REPOSITORY,'GITHUB_EVENT_NAME':'workflow_dispatch','GITHUB_ACTOR':b.OWNER,
                'GITHUB_TRIGGERING_ACTOR':b.OWNER,'GITHUB_RUN_ATTEMPT':'1','GITHUB_RUN_ID':rid,
                'GITHUB_SHA':pin['commit'],'GITHUB_WORKFLOW_SHA':pin['commit'],'GITHUB_REF':pin['ref'],
                'GITHUB_WORKFLOW_REF':b.REPOSITORY+'/'+pin['workflow_path']+'@'+pin['ref'],'GITHUB_TOKEN':'inert'}
    def clock(self): return self.t
    def now(self): return self.start+timedelta(seconds=self.t)
    def stamp(self): return self.now().isoformat().replace('+00:00','Z')
    def pause(self,value): self.t+=value
    def read(self,response,size,deadline): b.limit(deadline,self.clock);return response.stream.read(size)
    def open(self,url,headers,timeout):
        assert url.startswith('https://api.github.com/repos/'+b.REPOSITORY+'/')
        route=url.split(b.REPOSITORY+'/',1)[1];self.calls.append(route)
        if route.startswith('actions/workflows/'):
            rows=[copy.deepcopy(self.runs[22])] if 22 in self.runs else []
            data={'total_count':len(rows),'workflow_runs':rows}
        elif route.startswith('actions/runs/'):
            rid=int(route.split('/')[2])
            if route.endswith('/jobs?per_page=100&page=1'):data={'total_count':1,'jobs':[self.jobs[rid]]}
            elif '/artifacts?' in route:
                rows=[a for a in self.artifacts.values() if a['workflow_run']['id']==rid]
                data={'total_count':len(rows),'artifacts':rows}
            else:data=self.runs[rid]
        elif route.startswith('actions/artifacts/'):
            aid=int(route.split('/')[2]);data=self.archives[aid] if route.endswith('/zip') else self.artifacts[aid]
        elif route=='issues/7':data={'number':7,'user':{'login':b.OWNER},'state':'open'}
        elif route.startswith('issues/7/comments?'):data=self.comments
        elif route.startswith('issues/comments/'):data=next(c for c in self.comments if c['id']==int(route.split('/')[-1]))
        else:raise AssertionError(route)
        raw=data if isinstance(data,bytes) else json.dumps(data).encode()
        return SimpleNamespace(status=200,headers={},stream=io.BytesIO(raw))
    def upload(self,rid,name,member,body):
        out=io.BytesIO()
        with zipfile.ZipFile(out,'w') as z:z.writestr(member,body)
        raw=out.getvalue();aid=len(self.artifacts)+1
        self.archives[aid]=raw
        self.artifacts[aid]={'id':aid,'name':name,'expired':False,'size_in_bytes':len(raw),
            'digest':'sha256:'+b.digest(raw),'created_at':self.stamp(),
            'expires_at':(self.now()+timedelta(days=1)).isoformat().replace('+00:00','Z'),
            'workflow_run':{'id':rid,'head_sha':self.runs[rid]['head_sha'],'head_branch':self.runs[rid]['head_branch']}}
        return b.artifact_descriptor(self.artifacts[aid],body,issuer_run=rid if 'issuer-ready' in name else None)
    def prepare(self):
        # Old workflow would start the original challenge, then spend >60 seconds preparing issuer.
        self.t=71
        request=b.intent(self.config,self.qenv,self.qa,self.modules,**{k:v for k,v in self.kw.items() if k!='pause'})
        self.upload(11,b.REQUEST_NAME+'11-attempt1','ready-request.json',b.encoded(request))
        self.t=81
        ready=b.issuer_ready(self.config,self.ienv,self.issuer,self.modules,**self.kw)
        self.ready_ref=self.upload(22,b.READY_NAME+'11-attempt1','issuer-ready.json',b.encoded(ready))
        return ready
    def barrier(self): return b.ready_barrier(self.config,self.qenv,self.qa,self.modules,**self.kw)
    def challenge(self):
        stamp=b.challenge_clock(self.config,self.qenv,self.qa,self.modules,**{k:v for k,v in self.kw.items() if k!='pause'})
        self.qenv['COSTFLOW_QA_CHALLENGE_STARTED_UTC']=stamp
        self.challenge_body={'schema':'costflow.completed_qa_runtime_challenge.v1','approval':False,
            'owner_batch_sha256':'a'*64,'controller_source':b.CONTROLLER,
            'qa_context':b.qa_context(self.qenv,self.trust.account_sid())}
        self.challenge_ref=self.upload(11,'costflow-completed-qa-challenge-11-attempt1',
            'costflow-completed-qa-challenge.json',b.encoded(self.challenge_body))
    def consent(self,ready):
        # Created only by the inert owner fixture AFTER the original challenge exists.
        self.t+=2
        q={'schema':'inert.qa','enabled':True,'temporary_current_user_root_approved':True,
           'windows_rehearsal_qualified':True,'pending':[],'qa_context':ready['qa_context'],
           'signing_allowed':False,'installer_execution_allowed':False,'machine_trust_allowed':False,
           'trusted_publisher_allowed':False,'limits':{},'implementation':b.CONTROLLER,'source':{'test':'inert'}}
        o={'schema':'inert.outer','enabled':True,'installer_execution_allowed':True,'machine_public_trust_mutation_allowed':True,
           'owner_elevation_approved':True,'owner_interaction_approved':True,'signing_allowed':False,'production_allowed':False,
           'limits':{},'public_root_sha256':'d'*64,'controller_source':b.CONTROLLER,'source':q['source']}
        (self.trust.ROOT/self.trust.TEMPLATE).write_bytes(b.encoded(q))
        (self.outer.ROOT/'scripts/cloud_windows_outer_approval.disabled.json').write_bytes(b.encoded(o))
        qa_raw,outer_raw=b.encoded(q),b.encoded(o)
        auth={'schema':'costflow.qa_exact_run_delivery_authorization.v2','delivery_approved':True,
            'qualification_bridge_only':True,'unattended_allowed':False,'signing_allowed':False,'production_allowed':False,
            'controller_source':b.CONTROLLER,'delivery_code_sha256':b.digest(BRIDGE.read_bytes()),
            'issuer_pin':self.config['issuer_pin'],'qa_pin':self.config['qa_pin'],'qa_context':ready['qa_context'],
            'qa_job_started_utc':ready['qa_job_started_utc'],'challenge':self.challenge_ref,'readiness':self.ready_ref,
            'approval_hashes':{'qa':b.digest(qa_raw),'outer':b.digest(outer_raw)},'approved_utc':self.stamp(),
            'expires_utc':(b.utc(self.challenge_ref['created_utc'])+timedelta(seconds=60)).isoformat().replace('+00:00','Z')}
        auth_raw=b.encoded(auth)
        value={'schema':'costflow.qa_exact_run_owner_material.v1','readiness_json_sha256':b.digest(b.encoded(ready)),
            'owner_authorization_json':auth_raw.decode(),'owner_authorization_sha256':b.digest(auth_raw),
            'qa_approval_json':qa_raw.decode(),'outer_approval_json':outer_raw.decode()}
        self.comments=[{'id':1,'user':{'login':b.OWNER,'type':'User'},'issue_url':'https://api.github.com/repos/'+b.REPOSITORY+'/issues/7',
            'created_at':self.stamp(),'updated_at':self.stamp(),'body':b.OWNER_DELIVERY_MARKER+b.encoded(value).decode()}]
        return auth_raw,qa_raw,outer_raw
    def complete_issuer(self):
        for x in [self.runs[22],self.jobs[22]]:x.update(status='completed',conclusion='success')
        out=io.BytesIO()
        with zipfile.ZipFile(out,'w') as z:
            for p in (self.issuer/'costflow-qa-exact-run-owner/packet').iterdir():z.writestr(p.name,p.read_bytes())
        aid=len(self.artifacts)+1;raw=out.getvalue();self.archives[aid]=raw
        self.artifacts[aid]={'id':aid,'name':'costflow-qa-exact-run-approvals-11-attempt1','expired':False,
            'size_in_bytes':len(raw),'digest':'sha256:'+b.digest(raw),'created_at':self.stamp(),
            'expires_at':(self.now()+timedelta(days=1)).isoformat().replace('+00:00','Z'),
            'workflow_run':{'id':22,'head_sha':self.runs[22]['head_sha'],'head_branch':self.runs[22]['head_branch']}}


def test_old_order_exhausts_window_then_corrected_full_delivery(tmp_path):
    h=Harness(tmp_path)
    with pytest.raises(b.Rejected,match='DEADLINE'):
        b.deadline_for({'expires_utc':(h.start+timedelta(seconds=61)).isoformat().replace('+00:00','Z')},
                       h.start+timedelta(seconds=81),lambda:81)
    ready=h.prepare()
    assert ready['approval'] is False and not h.comments
    h.barrier();h.challenge();original=h.qenv['COSTFLOW_QA_CHALLENGE_STARTED_UTC']
    bodies=h.consent(ready)
    b.issuer_wait(h.config,h.ienv,h.issuer,h.modules,**h.kw)
    packet=h.issuer/'costflow-qa-exact-run-owner/packet'
    assert [(packet/name).read_bytes() for name in ['owner-authorization.json','qa-approval.json','outer-approval.json']]==list(bodies)
    h.complete_issuer()
    cfg=b.encoded(h.config)
    result=b.receiver(cfg,b.digest(cfg),h.qenv,h.qa,h.modules,**h.kw)
    assert result['issuer_run_id']=='22' and h.qenv['COSTFLOW_QA_CHALLENGE_STARTED_UTC']==original
    assert result['_deadline_monotonic']<=b.utc(original).timestamp()-h.start.timestamp()+60
    with pytest.raises(b.Rejected,match='LOCAL_REPLAY'):b.receiver(cfg,b.digest(cfg),h.qenv,h.qa,h.modules,**h.kw)


@pytest.mark.parametrize('mutation,code',[
    ('source','RUN_PROVENANCE'),('attempt','RUN_PROVENANCE'),('ref','RUN_PROVENANCE'),
    ('cancel','ISSUER_TERMINAL'),('missing','DEADLINE'),('sid','READY_REQUEST'),
    ('stale','READY_STALE'),('batch','ORIGINAL_CLOCK'),('archive','ARCHIVE_HASH')])
def test_no_challenge_for_invalid_or_missing_readiness(tmp_path,mutation,code):
    h=Harness(tmp_path);h.prepare()
    if mutation=='source':h.runs[22]['head_sha']='f'*40
    if mutation=='attempt':h.runs[22]['run_attempt']=2
    if mutation=='ref':h.runs[22]['head_branch']='wrong'
    if mutation=='cancel':h.runs[22].update(status='completed',conclusion='cancelled')
    if mutation=='missing':del h.runs[22]
    if mutation=='sid':h.trust.account_sid=lambda:'S-1-5-21-456'
    if mutation=='stale':h.t=142
    if mutation=='batch':h.t=1171
    if mutation=='archive':h.archives[2]+=b'x'
    with pytest.raises((b.Rejected,KeyError),match=code):h.barrier()
    assert not (h.qa/'costflow-exact-run-delivery/challenge.claim').exists()
    assert not (h.issuer/'costflow-qa-exact-run-owner/packet').exists()


@pytest.mark.parametrize('mutation,code',[('cancel','LIVE_RUN'),('stale','READY_STALE'),('replay','LOCAL_REPLAY'),('sid','READY_BINDING')])
def test_recheck_before_original_clock(tmp_path,mutation,code):
    h=Harness(tmp_path);h.prepare();h.barrier()
    if mutation=='cancel':h.runs[22].update(status='completed',conclusion='cancelled')
    if mutation=='stale':h.t=142
    if mutation=='sid':h.trust.account_sid=lambda:'S-1-5-21-456'
    if mutation=='replay':h.challenge()
    with pytest.raises(b.Rejected,match=code):b.challenge_clock(h.config,h.qenv if mutation!='replay' else {k:v for k,v in h.qenv.items() if k!='COSTFLOW_QA_CHALLENGE_STARTED_UTC'},h.qa,h.modules,**{k:v for k,v in h.kw.items() if k!='pause'})


@pytest.mark.parametrize('mutation,code',[('foreign','OWNER_COMMENT_IDENTITY'),('edited','OWNER_COMMENT_IDENTITY'),
    ('early','OWNER_COMMENT_TIME'),('duplicate','OWNER_COMMENT_REPLAY'),('wrong_hash','AUTHORIZATION_HASH'),
    ('wrong_ready','DEADLINE'),('timeout','DEADLINE'),('qa_cancel','LIVE_RUN')])
def test_deferred_owner_decision_fails_closed(tmp_path,mutation,code):
    h=Harness(tmp_path);ready=h.prepare();h.barrier();h.challenge();h.consent(ready)
    if mutation=='foreign':h.comments[0]['user']['login']='other'
    if mutation=='edited':h.comments[0]['updated_at']=h.start.isoformat().replace('+00:00','Z')
    if mutation=='early':h.comments[0]['created_at']=h.comments[0]['updated_at']=h.start.isoformat().replace('+00:00','Z')
    if mutation=='duplicate':h.comments.append(copy.deepcopy(h.comments[0]))
    if mutation in {'wrong_hash','wrong_ready'}:
        value=json.loads(h.comments[0]['body'].split('\n',1)[1]);value['owner_authorization_sha256' if mutation=='wrong_hash' else 'readiness_json_sha256']='f'*64
        h.comments[0]['body']=b.OWNER_DELIVERY_MARKER+b.encoded(value).decode()
    if mutation=='timeout':h.comments=[]
    if mutation=='qa_cancel':h.runs[11].update(status='completed',conclusion='cancelled')
    with pytest.raises(b.Rejected,match=code):b.issuer_wait(h.config,h.ienv,h.issuer,h.modules,**h.kw)
    assert not (h.issuer/'costflow-qa-exact-run-owner/packet').exists()


def test_batch_bound_not_extended_by_handshake(tmp_path):
    h=Harness(tmp_path);ready=h.prepare();h.t=1165
    ready['created_utc']=h.stamp();ready['expires_utc']=(h.start+timedelta(seconds=1225)).isoformat().replace('+00:00','Z')
    with pytest.raises(b.Rejected,match='READY_STALE'):b.validate_ready(ready,h.config,ready['request'],ready['qa_context'],h.now())


def test_closed_workflows_and_original_challenge_order():
    root=ROOT/'candidate/.github/workflows'
    qa=yaml.safe_load((root/'cloud-signing-prepared.yml').read_text());issuer=yaml.safe_load((root/'cloud-qa-exact-run-approval-owner.disabled.yml').read_text())
    assert qa['jobs']['completed_package_qa']['if'] is False
    assert issuer['jobs']['exact_run_approvals']['if'] is False
    assert issuer['jobs']['exact_run_approvals']['timeout-minutes'] == 3
    assert qa['permissions']==issuer['permissions']=={}
    inputs=issuer['on']['workflow_dispatch']['inputs']
    assert not {'owner_authorization_json','qa_approval_json','outer_approval_json'}&inputs.keys()
    steps=qa['jobs']['completed_package_qa']['steps'];names=[s.get('name','') for s in steps]
    assert names.index('Authenticate the already prepared independent issuer before challenge')<names.index('Retain original challenge clock BEFORE existing challenge creation/upload')<names.index('Read-only runtime challenge; no approval or trust mutation')
    assert issuer['jobs']['exact_run_approvals']['permissions']=={'actions':'read','issues':'read'}
    assert all(s.get('with',{}).get('overwrite') is False for s in issuer['jobs']['exact_run_approvals']['steps'] if s.get('uses','').startswith('actions/upload-artifact@'))

@pytest.mark.parametrize('mutation,code', [('run','READY_BINDING'),('attempt','READY_BINDING'),
    ('auth_sid','OWNER_COMMENT_BINDING'),('source','SOURCE'),('expiry','DEADLINE')])
def test_exact_authorization_cannot_substitute_runtime_identity(tmp_path,mutation,code):
    h=Harness(tmp_path);ready=h.prepare();h.barrier();h.challenge();h.consent(ready)
    row=h.comments[0];value=json.loads(row['body'].split('\n',1)[1]);auth=json.loads(value['owner_authorization_json'])
    if mutation=='run':auth['readiness']['issuer_run_id']='23'
    if mutation=='attempt':auth['readiness']['issuer_attempt']=2
    if mutation=='auth_sid':auth['qa_context']['account_sid']='S-1-5-21-456'
    if mutation=='source':auth['delivery_code_sha256']='f'*64
    if mutation=='expiry':auth['expires_utc']=(h.now()+timedelta(seconds=61)).isoformat().replace('+00:00','Z')
    value['owner_authorization_json']=b.encoded(auth).decode();value['owner_authorization_sha256']=b.digest(b.encoded(auth))
    row['body']=b.OWNER_DELIVERY_MARKER+b.encoded(value).decode()
    expected='READINESS_DESCRIPTOR' if mutation=='attempt' else 'READINESS_BINDING' if mutation=='run' else code
    with pytest.raises(b.Rejected,match=expected):b.issuer_wait(h.config,h.ienv,h.issuer,h.modules,**h.kw)
    assert not (h.issuer/'costflow-qa-exact-run-owner/packet').exists()


def test_cancellation_during_wait_never_materializes_authority(tmp_path):
    h=Harness(tmp_path);h.prepare();h.barrier();h.challenge()
    def cancel(_):raise KeyboardInterrupt
    args={**h.kw,'pause':cancel}
    with pytest.raises(KeyboardInterrupt):b.issuer_wait(h.config,h.ienv,h.issuer,h.modules,**args)
    assert not (h.issuer/'costflow-qa-exact-run-owner/packet').exists()
    assert not (h.qa/'costflow-derived-qa-approval/approval.json').exists()


def test_duplicate_issuer_never_passes_ready_barrier(tmp_path):
    h=Harness(tmp_path);h.prepare();original=h.open
    def duplicate(url,headers,timeout):
        result=original(url,headers,timeout)
        if 'actions/workflows/' in url:
            row=copy.deepcopy(h.runs[22]);row['id']=23
            raw=json.dumps({'total_count':2,'workflow_runs':[h.runs[22],row]}).encode()
            return SimpleNamespace(status=200,headers={},stream=io.BytesIO(raw))
        return result
    h.open=duplicate
    with pytest.raises(b.Rejected,match='AMBIGUOUS_ISSUER'):h.barrier()
    assert not (h.qa/'costflow-exact-run-delivery/challenge.claim').exists()


def test_no_apply_keeps_entrypoint_closed(tmp_path):
    assert b.main(['intent','--controller-root',str(tmp_path)])==2

"""Real versioned controller closures with explicitly offline CI/native records."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
import test_fixed_signing_workflow_serial as serial

from scripts import install_fixed_signing_entry as installer

ROOT = Path(__file__).resolve().parents[1]
PRODUCT = "496184e3c614a442a3ec4809786f1a1796b07a9d"


@pytest.fixture(scope="module")
def packet(tmp_path_factory):
    output = tmp_path_factory.mktemp("control-rebind") / "packet"
    manifest = installer.control_rebind_package(ROOT, output)
    return {"manifest": manifest, "archive": output / "signing-complete37.zip", "root": output}


@pytest.fixture
def prospective_job(packet, tmp_path, request, monkeypatch):
    monkeypatch.setattr(serial, "SOURCE", PRODUCT)
    monkeypatch.setattr(serial, "PRODUCER", packet["manifest"]["producer"]["identity"]["commit"])
    monkeypatch.setattr(serial, "REF", packet["manifest"]["signing"]["ref"])
    return serial.serial_job.__wrapped__(tmp_path, request, binding_packet=packet)


def test_complete_rebind_workflow_serial_success(prospective_job):
    serial.test_actual_complete_workflow_serial_success(prospective_job)
    receipt = json.loads((prospective_job["root"] / "serial-receipt.json").read_bytes())
    assert receipt["workflow_sha256"] == "f12a6898a1beff14ea505dea3d7fb064aa5010fa8f9a484b0af80b830785eb6c"
    assert len(receipt["candidate_files"]) == 37
    assert not receipt["native_qualified"] and not receipt["real_network_calls"]


@pytest.mark.parametrize("failure", ["key-cleanup", "root-cleanup"])
def test_complete_rebind_cleanup_failures(prospective_job, failure):
    serial.test_actual_serial_native_negative_cleanup_blocks_result_upload(prospective_job, failure)


@pytest.mark.parametrize("failure", ["sdk-failure", "prepare-no-output", "prepare-bad-hash", "diagnostic-process"])
def test_complete_rebind_handoff_failures(prospective_job, failure):
    serial.test_actual_serial_handoff_faults_stop_before_private_scope_and_keep_diagnostics(prospective_job, failure)


def test_actual_new_producer_authority_and_source_contract(packet, tmp_path):
    producer = packet["manifest"]["producer"]
    checkout = tmp_path / "producer"
    checkout.mkdir()
    serial.git(checkout, "init", "-q")
    objects = Path(serial.git(ROOT, "rev-parse", "--path-format=absolute", "--git-common-dir")) / "objects"
    (checkout / ".git/objects/info/alternates").write_text(str(objects) + "\n")
    serial.git(checkout, "checkout", "-q", "--detach", producer["identity"]["commit"])
    specification = tmp_path / "specification.json"
    specification.write_bytes(installer.encoded({"producer": producer, "product": PRODUCT}))
    code = r'''
import base64,copy,hashlib,importlib.util,json,os,subprocess,sys
from pathlib import Path
root=Path.cwd();spec=json.loads(Path(sys.argv[1]).read_bytes());pins=spec['producer'];product=spec['product']
module=importlib.util.spec_from_file_location('actual_producer',root/'scripts/generic_producer/producer.py')
p=importlib.util.module_from_spec(module);module.loader.exec_module(p)
policy=p.load(root/p.POLICY_PATH);batch='6'*64
authority={'schema':'costflow.generic_unsigned_producer_authority.v1','enabled':True,
 'implementation':pins['identity'],'policy_sha256':pins['policy_canonical_sha256'],
 'workflow_sha256':pins['workflow_sha256'],'billing_evidence_sha256':'7'*64,'authorization_batch':batch}
request={'source_commit':product,'authorization_batch':batch}
context={'GITHUB_ACTIONS':'true','GITHUB_REPOSITORY':p.REPOSITORY,'GITHUB_EVENT_NAME':'workflow_dispatch',
 'GITHUB_REF':'refs/tags/'+p.REF,'GITHUB_ACTOR':p.OWNER,'GITHUB_TRIGGERING_ACTOR':p.OWNER,
 'GITHUB_RUN_ATTEMPT':'1','RUNNER_OS':'Windows','RUNNER_ENVIRONMENT':'github-hosted',
 'GITHUB_SHA':pins['identity']['commit'],'GITHUB_WORKFLOW_SHA':pins['identity']['commit'],'GITHUB_RUN_ID':'100'}
p.verify_authority(policy,authority,request,context,platform='win32')
_,_,contract=p.controls()
assert p.REF==contract.GENERIC_PRODUCER_BRANCH=='costflow-unsigned-generic-v2'
assert policy['required_ci']['workflow_sha256']=='429451f3d3050a08fc5dd5793b267d2b987ee804e7ddd4e769930ed8c7c2ab68'
rejected=[]
def reject(name,call):
 try:call()
 except Exception as error:rejected.append({'case':name,'code':getattr(error,'code',type(error).__name__)})
 else:raise AssertionError('accepted '+name)
for ref in ['refs/tags/costflow-unsigned-generic-v1','refs/tags/costflow-unsigned-generic-v3','refs/heads/costflow-unsigned-generic-v2']:
 reject(ref,lambda ref=ref:p.verify_authority(policy,authority,request,{**context,'GITHUB_REF':ref},platform='win32'))
for key in ['policy_sha256']:
 bad=copy.deepcopy(authority);bad[key]='f'*64
 reject(key,lambda bad=bad:p.verify_authority(policy,bad,request,context,platform='win32'))
rule={'producer_policy':{'workflow_path':p.WORKFLOW,'workflow_sha256':pins['workflow_sha256'],
 'code_commit':pins['identity']['commit'],'branches':[p.REF],'branch_prefixes':[],
 'events':['workflow_dispatch'],'actors':[p.OWNER],'artifact_name':p.ARTIFACT},
 'required_ci':[p.CI_RULE],'execution_enabled':True}
contract.validate_strategy(rule)
bad=copy.deepcopy(rule);bad['producer_policy']['branches']=['costflow-unsigned-generic-v1']
reject('receiver old producer branch',lambda:contract.validate_strategy(bad))
def git_blob(path,commit):
 raw=subprocess.check_output(['git','show',commit+':'+path],timeout=30)
 return {'path':path,'type':'file','encoding':'base64','size':len(raw),
  'sha':hashlib.sha1(b'blob '+str(len(raw)).encode()+b'\0'+raw).hexdigest(),'content':base64.b64encode(raw).decode()}
branch='cloud/generic-product/acceptance-48cf9d3f-d7a3afb348bc';main='aadf87b20354c3908d648c0765de8c90a7372094'
run={'id':400,'run_attempt':1,'event':'pull_request','head_sha':product,'head_commit':{'id':product},
 'head_branch':branch,'path':p.CI,'status':'completed','conclusion':'success',
 'repository':{'full_name':p.REPOSITORY,'fork':False},'head_repository':{'full_name':p.REPOSITORY,'fork':False},
 'actor':{'login':p.OWNER},'triggering_actor':{'login':p.OWNER},
 'pull_requests':[{'number':3,'head':{'ref':branch,'sha':product},'base':{'ref':'main','sha':main}}]}
pr={'number':3,'state':'open','merged':False,'user':{'login':p.OWNER},
 'head':{'ref':branch,'sha':product,'repo':{'full_name':p.REPOSITORY,'fork':False}},
 'base':{'ref':'main','sha':main,'repo':{'full_name':p.REPOSITORY,'fork':False}}}
jobs={'attempt':1,'total_count':3,'jobs':[{'id':401+i,'run_id':400,'run_attempt':1,'head_sha':product,
 'name':name,'status':'completed','conclusion':'success'} for i,name in enumerate(p.CI_RULE['required_job_names'])]}
proof={'schema':'costflow.fixed_source_proof.v1','source_commit':{'sha':product,'tree':{'sha':subprocess.check_output(
 ['git','rev-parse',product+'^{tree}'],text=True).strip()}},'source_files':[git_blob(name,product) for name in sorted(p.SOURCE_PATHS)],
 'producer_workflow':git_blob(p.WORKFLOW,pins['identity']['commit']),
 'required_ci':[{'workflow_path':p.CI,'runs':[{'run':run,'workflow':git_blob(p.CI,product),'jobs':jobs,'pull_request':pr}]}]}
locks=[git_blob(name,product) for name in sorted(p.LOCK_PATHS)]
profile=p.source_profile(proof,locks,p.load(root/'scripts/cloud_signing_policy.json'),product)
assert profile['source']['commit']==product
bad=copy.deepcopy(proof);bad['required_ci'][0]['runs'][0]['jobs']['jobs'][2]['conclusion']='skipped'
reject('missing required CI execution',lambda:p.source_profile(bad,locks,p.load(root/'scripts/cloud_signing_policy.json'),product))
bad=copy.deepcopy(proof);bad['required_ci'][0]['runs'][0]['workflow']=git_blob(p.CI,'0bb4555127f4db8ab82198854c7610a0b2261a2f')
reject('old CI bytes',lambda:p.source_profile(bad,locks,p.load(root/'scripts/cloud_signing_policy.json'),product))
bad=copy.deepcopy(rule);bad['producer_policy']['workflow_sha256']='f'*64
reject('wrong producer workflow bytes',lambda:contract._workflow(proof['producer_workflow'],bad['producer_policy']))
print(json.dumps({'actual_producer_authority':True,'actual_shared_source_strategy':True,'rejected':rejected,
 'actual_new_product_source_profile':True,'native_qualified':False,'api_calls':0,'authority_is_synthetic_test_data':True}))
'''
    env = {name: value for name, value in os.environ.items() if "TOKEN" not in name and "COSTFLOW_SIGNING_LEAF" not in name}
    result = subprocess.run([sys.executable, "-I", "-B", "-c", code, str(specification)],
                            cwd=checkout, env=env, capture_output=True, text=True, timeout=90)
    assert result.returncode == 0, result.stdout + result.stderr
    receipt = json.loads(result.stdout)
    assert len(receipt["rejected"]) == 8
    (tmp_path / "producer-authority-receipt.json").write_bytes(installer.encoded(receipt))


def test_actual_receiver_v3_authority_rejects_old_and_unknown_routes(prospective_job):
    code = r'''
import copy,json,os
from pathlib import Path
from scripts import cloud_fixed_signing_runtime as runtime
api=Path(os.environ['RUNNER_TEMP'])/'costflow-fixed-api'
policy=runtime.load(Path('scripts/cloud_fixed_signing_policy.json'));authority=runtime.load(api/'authority.json')
context=runtime.environment_context();sha=runtime.gate._sha256(Path('scripts/cloud_fixed_signing_policy.json'))
runtime.check_authority(policy,authority,context,sha)
assert runtime.fixed.REF=='costflow-signing-fixed-v3'
profile=runtime.load(runtime.RUNTIME/'cloud_signing_policy.json',runtime.INPUT_POLICY_SHA)
approval={**authority['approval_template'],'implementation':authority['implementation']}
runtime.gate.verify_owner_authority(profile,approval,context,expected_ref='refs/tags/'+runtime.fixed.REF)
for route in ['refs/tags/costflow-signing-fixed-v1','refs/tags/costflow-signing-fixed-v2','refs/tags/costflow-signing-fixed-v4','refs/heads/costflow-signing-fixed-v3']:
 bad={**context,'ref':route}
 try:runtime.check_authority(policy,authority,bad,sha)
 except Exception:pass
 else:raise AssertionError('runtime accepted '+route)
 try:runtime.gate.verify_owner_authority(profile,approval,bad,expected_ref='refs/tags/'+runtime.fixed.REF)
 except Exception:pass
 else:raise AssertionError('shared preflight accepted '+route)
print(json.dumps({'actual_runtime_v3':True,'actual_shared_preflight_v3':True,'rejected_routes':4,'native_qualified':False}))
'''
    result = subprocess.run([sys.executable, "-B", "-c", code], cwd=prospective_job["entry"],
                            env=prospective_job["env"], capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stdout + result.stderr

"""Real versioned controller closures with explicitly offline CI/native records."""

import copy
import json
import os
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest
import test_fixed_signing_workflow_serial as serial
from test_fixed_signing_owner_installation import Api

from scripts import install_fixed_signing_entry as installer

ROOT = Path(__file__).resolve().parents[1]
PRODUCT = "5713c498bd7121e0d91cc20ad2eb6eaceeb20547"
CLEANUP_PRODUCT = "a3bcc27fd2af165a055a907b8ca8ecd402881a83"
CLEANUP_CI_SHA256 = "c32cbfbd5249841e9cf5745206c64e8e8ce2f978f08dd7c7f1e76937de678791"


class OwnerApi(Api):
    """Original owner blobs/Git objects with an injected transport, no network."""
    def __init__(self, baseline, files):
        super().__init__()
        self.parent, self.tree = baseline["parent"], baseline["tree"]
        self.entries, self.variables = copy.deepcopy(baseline["entries"]), copy.deepcopy(baseline["variables"])
        self.workflows = copy.deepcopy(baseline["workflows"])
        self.tags, self.new_tag = copy.deepcopy(baseline["preserved_tags"]), None
        self.blobs.update({installer.object_id("blob", raw): raw for raw in files.values()})
        self.blobs[installer.object_id("blob", b"preserve unrelated owner bytes\n")] = b"preserve unrelated owner bytes\n"
        self.active = False
        self.default_branch = "main"
        self.injected = None

    def call(self, method, suffix, body=None, missing=False):
        if self.injected:
            self.injected(method, suffix, body)
        handled = True
        if method == "GET" and suffix == "":
            result = {"full_name": installer.REPO, "private": True, "owner": {"login": "justintanghx"},
                      "default_branch": self.default_branch, "id": 999}
        elif method == "GET" and suffix.startswith("/git/ref/tags/"):
            name = suffix.rsplit("/", 1)[1]
            tag = self.new_tag if name == installer.REBIND_TAG else self.tags[name]
            result = None if tag is None else {"object": tag}
        elif method == "GET" and suffix.startswith("/actions/runs?"):
            result = {"total_count": int(self.active), "workflow_runs": [{"id": 900}] if self.active else []}
        elif method == "GET" and suffix.startswith("/git/commits/"):
            oid = suffix.rsplit("/", 1)[1]
            result = {"sha": oid, "tree": {"sha": self.tree if oid == self.parent else self.target_tree},
                      "parents": [] if oid == self.parent else [{"sha": self.parent}]}
        elif method == "GET" and suffix.startswith("/git/trees/"):
            oid = suffix.rsplit("/", 1)[1].split("?")[0]
            entries = self.entries if oid == self.tree else self.target_entries
            result = {"truncated": False, "tree": [{"path": p, "type": "blob", **row} for p, row in entries.items()]}
        elif method == "POST" and suffix == "/git/refs":
            assert body["ref"] == "refs/tags/" + installer.REBIND_TAG and self.new_tag is None
            self.new_tag = {"type": "commit", "sha": body["sha"]}
            result = {}
        elif method == "PATCH" and suffix.startswith("/actions/variables/"):
            assert body["name"] == suffix.rsplit("/", 1)[1]
            self.variables[body["name"]] = body["value"]
            result = {}
        else:
            handled = False
            result = super().call(method, suffix, body, missing)
        if handled:
            self.calls.append((method, suffix, copy.deepcopy(body)))
        return result


@pytest.fixture(scope="module")
def packet(tmp_path_factory):
    output = tmp_path_factory.mktemp("control-rebind") / "packet"
    manifest = installer.control_rebind_package(ROOT, output)
    return {"manifest": manifest, "archive": output / "signing-complete37.zip", "root": output}


@pytest.fixture(scope="module")
def cleanup_ci_packet(tmp_path_factory):
    output = tmp_path_factory.mktemp("control-rebind-cleanup-ci") / "packet"
    manifest = installer.control_rebind_package(ROOT, output, ci_workflow_sha256=CLEANUP_CI_SHA256)
    return {"manifest": manifest, "archive": output / "signing-complete37.zip", "root": output}


@pytest.fixture
def prospective_job(packet, tmp_path, request, monkeypatch):
    monkeypatch.setattr(serial, "SOURCE", PRODUCT)
    monkeypatch.setattr(serial, "PRODUCER", packet["manifest"]["producer"]["identity"]["commit"])
    monkeypatch.setattr(serial, "REF", packet["manifest"]["signing"]["ref"])
    return serial.serial_job.__wrapped__(tmp_path, request, binding_packet=packet)


@pytest.fixture
def cleanup_ci_job(cleanup_ci_packet, tmp_path, request, monkeypatch):
    monkeypatch.setattr(serial, "SOURCE", CLEANUP_PRODUCT)
    monkeypatch.setattr(serial, "PRODUCER", cleanup_ci_packet["manifest"]["producer"]["identity"]["commit"])
    monkeypatch.setattr(serial, "REF", cleanup_ci_packet["manifest"]["signing"]["ref"])
    return serial.serial_job.__wrapped__(tmp_path, request, binding_packet=cleanup_ci_packet)


def test_cleanup_ci_actual_receiver(cleanup_ci_job):
    test_actual_receiver_v5_authority_rejects_old_and_unknown_routes(cleanup_ci_job)


def test_cleanup_ci_complete_workflow(cleanup_ci_job):
    serial.test_actual_complete_workflow_serial_success(cleanup_ci_job)
    receipt = json.loads((cleanup_ci_job["root"] / "serial-receipt.json").read_bytes())
    assert len(receipt["candidate_files"]) == 37
    assert not receipt["native_qualified"] and not receipt["real_network_calls"]


def test_complete_rebind_workflow_serial_success(prospective_job):
    serial.test_actual_complete_workflow_serial_success(prospective_job)
    receipt = json.loads((prospective_job["root"] / "serial-receipt.json").read_bytes())
    assert receipt["workflow_sha256"] == installer.sha256((prospective_job["entry"] / installer.WORKFLOW).read_bytes())
    assert len(receipt["candidate_files"]) == 37
    assert not receipt["native_qualified"] and not receipt["real_network_calls"]


@pytest.mark.parametrize("failure", ["key-cleanup", "root-cleanup"])
def test_complete_rebind_cleanup_failures(prospective_job, failure):
    serial.test_actual_serial_native_negative_cleanup_blocks_result_upload(prospective_job, failure)


@pytest.mark.parametrize("failure", ["sdk-failure", "prepare-no-output", "prepare-bad-hash", "diagnostic-process"])
def test_complete_rebind_handoff_failures(prospective_job, failure):
    serial.test_actual_serial_handoff_faults_stop_before_private_scope_and_keep_diagnostics(prospective_job, failure)


@pytest.mark.parametrize("packet_name,product", [("packet", PRODUCT), ("cleanup_ci_packet", CLEANUP_PRODUCT)])
def test_actual_new_producer_authority_and_source_contract(request, tmp_path, packet_name, product):
    packet = request.getfixturevalue(packet_name)
    producer = packet["manifest"]["producer"]
    checkout = tmp_path / "producer"
    checkout.mkdir()
    serial.git(checkout, "init", "-q")
    objects = Path(serial.git(ROOT, "rev-parse", "--path-format=absolute", "--git-common-dir")) / "objects"
    (checkout / ".git/objects/info/alternates").write_text(str(objects) + "\n")
    serial.git(checkout, "checkout", "-q", "--detach", producer["identity"]["commit"])
    specification = tmp_path / "specification.json"
    specification.write_bytes(installer.encoded({"producer": producer, "product": product,
        "ci_sha256": packet["manifest"]["ci_workflow_sha256"]}))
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
assert policy['required_ci']['workflow_sha256']==p.CI_RULE['workflow_sha256']==spec['ci_sha256']
assert p.CI_RULE['required_job_names']==contract.CI_JOBS==[
 'windows-a','windows-b','windows-c','postgres-server','postgres-publication','postgres-coverage']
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
jobs={'attempt':1,'total_count':len(p.CI_RULE['required_job_names']),'jobs':[{'id':401+i,'run_id':400,'run_attempt':1,'head_sha':product,
 'name':name,'status':'completed','conclusion':'success'} for i,name in enumerate(p.CI_RULE['required_job_names'])]}
proof={'schema':'costflow.fixed_source_proof.v1','source_commit':{'sha':product,'tree':{'sha':subprocess.check_output(
 ['git','rev-parse',product+'^{tree}'],text=True).strip()}},'source_files':[git_blob(name,product) for name in sorted(p.SOURCE_PATHS)],
 'producer_workflow':git_blob(p.WORKFLOW,pins['identity']['commit']),
 'required_ci':[{'workflow_path':p.CI,'runs':[{'run':run,'workflow':git_blob(p.CI,product),'jobs':jobs,'pull_request':pr}]}]}
locks=[git_blob(name,product) for name in sorted(p.LOCK_PATHS)]
profile=p.source_profile(proof,locks,p.load(root/'scripts/cloud_signing_policy.json'),product)
assert profile['source']['commit']==product
for index,name in enumerate(p.CI_RULE['required_job_names']):
 bad=copy.deepcopy(proof);bad['required_ci'][0]['runs'][0]['jobs']['jobs'][index]['conclusion']='skipped'
 reject('missing required CI execution '+name,lambda bad=bad:p.source_profile(bad,locks,p.load(root/'scripts/cloud_signing_policy.json'),product))
bad=copy.deepcopy(proof);bad['required_ci'][0]['runs'][0]['workflow']=git_blob(p.CI,'0bb4555127f4db8ab82198854c7610a0b2261a2f')
reject('old CI bytes',lambda:p.source_profile(bad,locks,p.load(root/'scripts/cloud_signing_policy.json'),product))
if spec['ci_sha256']=='c32cbfbd5249841e9cf5745206c64e8e8ce2f978f08dd7c7f1e76937de678791':
 bad=copy.deepcopy(proof);bad['required_ci'][0]['runs'][0]['workflow']=git_blob(p.CI,'9c1c54f687b8742997753512ccbb5b7d5f1597f6')
 reject('historical six-job CI bytes',lambda:p.source_profile(bad,locks,p.load(root/'scripts/cloud_signing_policy.json'),product))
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
    assert len(receipt["rejected"]) == (14 if product == CLEANUP_PRODUCT else 13)
    (tmp_path / "producer-authority-receipt.json").write_bytes(installer.encoded(receipt))


def test_actual_receiver_v5_authority_rejects_old_and_unknown_routes(prospective_job):
    api = prospective_job["runner"] / "costflow-fixed-api"
    api.mkdir()
    (api / "authority.json").write_bytes(installer.encoded(prospective_job["authority"]))
    code = r'''
import copy,json,os
from pathlib import Path
from scripts import cloud_fixed_signing_runtime as runtime
api=Path(os.environ['RUNNER_TEMP'])/'costflow-fixed-api'
policy=runtime.load(Path('scripts/cloud_fixed_signing_policy.json'));authority=runtime.load(api/'authority.json')
context=runtime.environment_context();sha=runtime.gate._sha256(Path('scripts/cloud_fixed_signing_policy.json'))
runtime.check_authority(policy,authority,context,sha)
assert runtime.fixed.REF=='costflow-signing-fixed-v5'
profile=runtime.load(runtime.RUNTIME/'cloud_signing_policy.json',runtime.INPUT_POLICY_SHA)
approval={**authority['approval_template'],'implementation':authority['implementation']}
runtime.gate.verify_owner_authority(profile,approval,context,expected_ref='refs/tags/'+runtime.fixed.REF)
for route in ['refs/tags/costflow-signing-fixed-v1','refs/tags/costflow-signing-fixed-v2','refs/tags/costflow-signing-fixed-v3','refs/tags/costflow-signing-fixed-v4','refs/tags/costflow-signing-fixed-v6','refs/heads/costflow-signing-fixed-v5']:
 bad={**context,'ref':route}
 try:runtime.check_authority(policy,authority,bad,sha)
 except Exception:pass
 else:raise AssertionError('runtime accepted '+route)
 try:runtime.gate.verify_owner_authority(profile,approval,bad,expected_ref='refs/tags/'+runtime.fixed.REF)
 except Exception:pass
 else:raise AssertionError('shared preflight accepted '+route)
print(json.dumps({'actual_runtime_v5':True,'actual_shared_preflight_v5':True,'rejected_routes':6,'native_qualified':False}))
'''
    result = subprocess.run([sys.executable, "-B", "-c", code], cwd=prospective_job["entry"],
                            env=prospective_job["env"], capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.parametrize("historical_routes", [(4,), (3, 4)])
@pytest.mark.parametrize("packet_name", ["packet", "cleanup_ci_packet"])
def test_owner_plan_preserves_files_and_later_artifact_keeps_frozen_identity(request, tmp_path, historical_routes, packet_name):
    packet = request.getfixturevalue(packet_name)
    files = {path: (ROOT / path).read_bytes() for path in installer.carrier.FILES}
    files[installer.WORKFLOW] = (ROOT / "scripts/fixed_signing_installation/cloud-signing-fixed.enabled.yml").read_bytes()
    for path in (installer.WORKFLOW, "scripts/Get-CostFlowFixedSigningMetadata.ps1",
                 "scripts/fixed_signing_runtime/Invoke-CostFlowCurrentUserRoot.ps1"):
        files[path] = files[path].replace(b"costflow-signing-fixed-v1", b"costflow-signing-fixed-v4")
    files["scripts/cloud_fixed_signing.py"] = files["scripts/cloud_fixed_signing.py"].replace(
        b'REF = "costflow-signing-fixed-v1"', b'REF = "costflow-signing-fixed-v4"')
    gate_path = "scripts/fixed_signing_runtime/release_signing_preflight.py"
    files[gate_path] = files[gate_path].replace(b'"refs/tags/costflow-signing-fixed-v2"},',
        b'"refs/tags/costflow-signing-fixed-v2"' + b''.join(
            b',\n                             "refs/tags/costflow-signing-fixed-v' + str(n).encode() + b'"'
            for n in historical_routes) + b'},')
    policy = json.loads(files["scripts/cloud_fixed_signing_policy.json"])
    policy.update(ref="costflow-signing-fixed-v4", execution_enabled=True)
    policy["authorizations"] = dict.fromkeys(policy["authorizations"], True)
    policy["producer_policy"].update(code_commit="0bb4555127f4db8ab82198854c7610a0b2261a2f",
        workflow_sha256="7a0254051916adc01458fb686dae3ca7f6d02df235e9cd5d69ef9d372c956a16")
    policy["required_ci"][0]["workflow_sha256"] = "0e627c5138851fe4c526d5736f3d411e75ea3a5b16a376828cc65e5cdead8f26"
    files["scripts/cloud_fixed_signing_policy.json"] = installer.encoded(policy)
    source_map = json.loads(files["scripts/fixed_signing_runtime/source-map.json"])
    source_map["files"]["Invoke-CostFlowCurrentUserRoot.ps1"].update(
        adapted_sha256=installer.sha256(files["scripts/fixed_signing_runtime/Invoke-CostFlowCurrentUserRoot.ps1"]),
        policy_path_only_since_a471=False, reviewed_fixed_v4_ref_substitution=True)
    source_map["files"]["release_signing_preflight.py"]["adapted_sha256"] = installer.sha256(files[gate_path])
    source_map["python_predicates"]["verify_owner_authority"]["reviewed_added_routes"] = [
        "refs/tags/costflow-signing-fixed-v2"] + [
        "refs/tags/costflow-signing-fixed-v" + str(n) for n in historical_routes]
    files["scripts/fixed_signing_runtime/source-map.json"] = installer.encoded(source_map)
    owner_repo = tmp_path / "owner-repo"
    owner_repo.mkdir()
    for path, raw in files.items():
        target = owner_repo / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(raw)
    (owner_repo / "README.md").write_bytes(b"preserve unrelated owner bytes\n")
    serial.git(owner_repo, "init", "-q")
    serial.git(owner_repo, "add", "--all")
    serial.git(owner_repo, "-c", "user.name=Offline owner fixture", "-c", "user.email=fixture@example.invalid",
               "commit", "-qm", "offline v4 owner baseline")
    old_identity = {"commit": serial.git(owner_repo, "rev-parse", "HEAD"),
                    "tree": serial.git(owner_repo, "rev-parse", "HEAD^{tree}")}
    _, _, _, variables = installer.authority(files, old_identity, "5" * 64, "200", "7" * 64, 1160)
    entries = {path: {"mode": "100644", "sha": installer.object_id("blob", raw)} for path, raw in files.items()}
    entries["README.md"] = {"mode": "100644", "sha": installer.object_id("blob", b"preserve unrelated owner bytes\n")}
    baseline = {"parent": old_identity["commit"], "tree": installer.tree_id(entries), "entries": entries,
        "workflows": [{"id": 123, "path": installer.WORKFLOW, "state": "active"}],
        "variables": variables, "new_tag": None, "preserved_tags": {
            "costflow-signing-fixed-v" + str(n): {"type": "commit", "sha": str(n) * 40 if n != 4 else old_identity["commit"]}
            for n in (1, 2, 3, 4)}, "repository_id": 999, "default_branch": "main",
        "required_secret_names_present": sorted(installer.SECRETS), "active_runs": []}
    assert baseline["tree"] == old_identity["tree"]
    baseline_path = tmp_path / "baseline.json"
    baseline_path.write_bytes(installer.encoded(baseline))
    archive = tmp_path / "owner-baseline37.zip"
    with zipfile.ZipFile(archive, "w") as zipped:
        for path, raw in files.items():
            member = zipfile.ZipInfo(path)
            member.create_system, member.external_attr = 3, 0o100644 << 16
            zipped.writestr(member, raw)
    manifest_path = packet["root"] / "control-rebind-manifest.json"
    baseline["new_tag"] = {"type": "commit", "sha": "8" * 40}
    baseline_path.write_bytes(installer.encoded(baseline))
    with pytest.raises(installer.Error, match="INSTALL_REBIND_BASELINE_SCOPE"):
        installer.control_rebind_plan(packet["root"], installer.sha256(manifest_path.read_bytes()),
            baseline_path, installer.sha256(baseline_path.read_bytes()), archive, tmp_path / "occupied-tag-plan",
            "6" * 64, "7" * 64, 1160)
    baseline["new_tag"] = None
    baseline_path.write_bytes(installer.encoded(baseline))
    bad_files = dict(files)
    map_path = "scripts/fixed_signing_runtime/source-map.json"
    bad_map = json.loads(bad_files[map_path])
    bad_map["files"]["Invoke-CostFlowCurrentUserRoot.ps1"]["adapted_sha256"] = "f" * 64
    bad_files[map_path] = installer.encoded(bad_map)
    bad_baseline = json.loads(installer.encoded(baseline))
    bad_baseline["entries"][map_path]["sha"] = installer.object_id("blob", bad_files[map_path])
    bad_baseline["tree"] = installer.tree_id(bad_baseline["entries"])
    bad_baseline_path = tmp_path / "stale-map-baseline.json"
    bad_baseline_path.write_bytes(installer.encoded(bad_baseline))
    bad_archive = tmp_path / "stale-map-baseline37.zip"
    with zipfile.ZipFile(bad_archive, "w") as zipped:
        for path, raw in bad_files.items():
            member = zipfile.ZipInfo(path)
            member.create_system, member.external_attr = 3, 0o100644 << 16
            zipped.writestr(member, raw)
    with pytest.raises(installer.Error, match="INSTALL_REBIND_BASELINE_SOURCE_MAP_HASH"):
        installer.control_rebind_plan(packet["root"], installer.sha256(manifest_path.read_bytes()),
            bad_baseline_path, installer.sha256(bad_baseline_path.read_bytes()), bad_archive,
            tmp_path / "stale-map-plan", "6" * 64, "7" * 64, 1160)
    output = tmp_path / "plan"
    for insufficient in (319, 320, 419):
        with pytest.raises(installer.Error, match="INSTALL_REBIND_RESOURCE_INPUT"):
            installer.control_rebind_plan(packet["root"], installer.sha256(manifest_path.read_bytes()),
                baseline_path, installer.sha256(baseline_path.read_bytes()), archive,
                tmp_path / f"insufficient-{insufficient}", "6" * 64, "7" * 64, insufficient)
        assert not (tmp_path / f"insufficient-{insufficient}").exists()
    plan = installer.control_rebind_plan(packet["root"], installer.sha256(manifest_path.read_bytes()),
        baseline_path, installer.sha256(baseline_path.read_bytes()), archive, output, "6" * 64, "7" * 64, 1160)
    assert plan["commit_body"]["parents"] == [baseline["parent"]]
    assert plan["reserved_weighted_minutes"] == {"ci": 270, "producer": 80, "signing": 70, "total": 420}
    assert plan["default_branch_must_remain"] == baseline["parent"] and "default_ref_body" not in plan
    assert "README.md" not in {row["path"] for row in plan["tree_body"]["tree"]}
    assert not plan["authority_bound_to_artifact"] and "variables" not in plan
    plan_path = output / "owner-rebind-plan.json"
    final = installer.control_rebind_authority(packet["root"], plan_path, installer.sha256(plan_path.read_bytes()),
                                               tmp_path / "artifact-authority", "200")
    assert final["candidate"] == plan["candidate"]
    variables = json.loads((tmp_path / "artifact-authority/variables.json").read_bytes())
    authority = json.loads(variables[installer.VARIABLES[1]])
    assert authority["implementation"] == plan["candidate"]
    assert authority["execution_scope"]["artifacts"] == ["200"]
    assert authority["approval_template"]["custody"] == json.loads(baseline["variables"][installer.VARIABLES[1]])["approval_template"]["custody"]
    api = OwnerApi(baseline, files)
    readback = installer.control_rebind_read(api, tmp_path / "fresh-owner-read")
    assert readback["original_controlled_blobs"] == 37 and readback["writes"] == 0
    assert json.loads((tmp_path / "fresh-owner-read/baseline.json").read_bytes()) == baseline
    assert all(method == "GET" for method, _suffix, _body in api.calls)
    installer.control_rebind_read(api, tmp_path / "inspect-uninstalled", inspect_existing=True)
    inspection = tmp_path / "inspect-uninstalled/baseline.json"
    with pytest.raises(installer.Error, match="INSTALL_REBIND_BASELINE_SCOPE"):
        installer.control_rebind_plan(packet["root"], installer.sha256(manifest_path.read_bytes()), inspection,
            installer.sha256(inspection.read_bytes()), tmp_path / "inspect-uninstalled/owner-baseline37.zip",
            tmp_path / "forbidden-inspection-plan", "6" * 64, "7" * 64, 1160)
    plan_hash, manifest_hash = installer.sha256(plan_path.read_bytes()), installer.sha256(manifest_path.read_bytes())
    exported = installer.control_rebind_requests(packet["root"], manifest_hash, plan_path, plan_hash, tmp_path / "native-owner-requests")
    assert exported["requests"] == 40 and exported["api_calls"] == 0
    operations = json.loads((tmp_path / "native-owner-requests/installation-requests.json").read_bytes())["requests"]
    assert [row["endpoint"] for row in operations[-3:]] == [installer.PREFIX + endpoint
        for endpoint in ("/git/trees", "/git/commits", "/git/refs")]
    assert operations[-1]["body"] == plan["tag_body"]
    installer.control_rebind_requests(packet["root"], manifest_hash, plan_path, plan_hash, tmp_path / "native-owner-later-requests",
        tmp_path / "artifact-authority", installer.sha256((tmp_path / "artifact-authority/variables.json").read_bytes()))
    later = json.loads((tmp_path / "native-owner-later-requests/installation-requests.json").read_bytes())["variable_requests"]
    assert [row["body"]["name"] for row in later] == [installer.VARIABLES[0], installer.VARIABLES[3],
                                                     installer.VARIABLES[1], installer.VARIABLES[2]]
    assert {row["body"]["name"]: row["body"]["value"] for row in later} == variables
    for failure in ("blob-race", "commit-race"):
        raced = OwnerApi(baseline, files)
        def change(_method, suffix, _body, raced=raced, failure=failure):
            if (_method, suffix) == ("POST", "/git/blobs" if failure == "blob-race" else "/git/commits"):
                raced.variables[installer.VARIABLES[3]] = "9" * 64
        raced.injected = change
        with pytest.raises(installer.Error, match="INSTALL_REBIND_BASELINE_CHANGED"):
            installer.control_rebind_tag(raced, packet["root"], manifest_hash, plan_path, plan_hash, tmp_path / failure)
        assert raced.new_tag is None and raced.parent == baseline["parent"]
        assert not any(row[0] == "POST" and row[1] == "/git/refs" for row in raced.calls)
    result = installer.control_rebind_tag(api, packet["root"], manifest_hash, plan_path, plan_hash, tmp_path / "install-tag")
    assert result["candidate"] == plan["candidate"] and api.parent == old_identity["commit"]
    assert api.tags == baseline["preserved_tags"] and api.variables == baseline["variables"]
    for phase in ("tag-readback", *installer.VARIABLES):
        raced = copy.deepcopy(api)
        if phase == "tag-readback":
            raced = OwnerApi(baseline, files)
            def drift(method, suffix, _body, raced=raced):
                if (method, suffix) == ("POST", "/git/refs"):
                    raced.tags[installer.PRESERVED_TAGS[0]]["sha"] = "9" * 40
            raced.injected = drift
            with pytest.raises(installer.Error, match="INSTALL_REBIND_BASELINE_CHANGED"):
                installer.control_rebind_tag(raced, packet["root"], manifest_hash, plan_path, plan_hash, tmp_path / phase)
            assert raced.variables == baseline["variables"]
        else:
            def drift(method, suffix, _body, raced=raced, phase=phase):
                if (method, suffix) == ("PATCH", "/actions/variables/" + phase):
                    raced.tags[installer.PRESERVED_TAGS[0]]["sha"] = "9" * 40
            raced.injected = drift
            with pytest.raises(installer.Error, match="INSTALL_REBIND_BASELINE_CHANGED"):
                installer.control_rebind_variables(raced, packet["root"], manifest_hash, plan_path, plan_hash,
                    tmp_path / "artifact-authority", installer.sha256((tmp_path / "artifact-authority/variables.json").read_bytes()),
                    tmp_path / phase)
            patch_names = [row[2]["name"] for row in raced.calls if row[0] == "PATCH"]
            order = [installer.VARIABLES[0], installer.VARIABLES[3], installer.VARIABLES[1], installer.VARIABLES[2]]
            assert patch_names == order[:order.index(phase) + 1]
        raced.injected = None
        inspection = tmp_path / (phase + "-inspect")
        result = installer.control_rebind_read(raced, inspection, inspect_existing=True)
        assert result["writes"] == 0 and not result["installation_plan_eligible"]
        assert json.loads((inspection / "baseline.json").read_bytes())["installation_plan_eligible"] is False
        assert json.loads((inspection / "baseline.json").read_bytes())["variables"] == raced.variables
    tag_call_count = len([row for row in api.calls if row[0] == "POST" and row[1] == "/git/refs"])
    assert tag_call_count == 1
    with pytest.raises(installer.Error, match="INSTALL_REBIND_BASELINE_CHANGED"):
        installer.control_rebind_tag(api, packet["root"], manifest_hash, plan_path, plan_hash, tmp_path / "repeat-tag")
    assert len([row for row in api.calls if row[0] == "POST" and row[1] == "/git/refs"]) == 1
    documents = tmp_path / "artifact-authority"
    result = installer.control_rebind_variables(api, packet["root"], manifest_hash, plan_path, plan_hash,
        documents, installer.sha256((documents / "variables.json").read_bytes()), tmp_path / "install-variables")
    assert result["public_variables_read_back"] == 4 and api.variables == variables
    assert [row[2]["name"] for row in api.calls if row[0] == "PATCH"] == [
        installer.VARIABLES[0], installer.VARIABLES[3], installer.VARIABLES[1], installer.VARIABLES[2]]
    assert all(row[1].startswith("/actions/variables/") for row in api.calls if row[0] == "PATCH")
    assert not result["dispatch_requested"] and not result["native_qualified"]
    for failure in ("active-run", "variable-drift", "main-drift", "branch-drift", "tag-drift", "bad-authority-hash"):
        blocked = OwnerApi(baseline, files)
        if failure == "active-run":
            blocked.active = True
        elif failure == "branch-drift":
            blocked.default_branch = "other"
        elif failure == "variable-drift":
            blocked.variables[installer.VARIABLES[3]] = "9" * 64
        elif failure == "tag-drift":
            blocked.tags[installer.PRESERVED_TAGS[0]]["sha"] = "9" * 40
        elif failure == "main-drift":
            blocked.injected = lambda method, suffix, _body, blocked=blocked: setattr(blocked, "tree", "9" * 40) if suffix == "/git/ref/heads/main" else None
        else:
            blocked.variables[installer.VARIABLES[2]] = "9" * 64
        with pytest.raises(installer.Error):
            installer.control_rebind_tag(blocked, packet["root"], manifest_hash, plan_path, plan_hash, tmp_path / failure)
        assert all(method == "GET" for method, _suffix, _body in blocked.calls)
        assert not (tmp_path / failure).exists()
    with zipfile.ZipFile(packet["archive"]) as zipped:
        for path in installer.carrier.FILES:
            (owner_repo / path).write_bytes(zipped.read(path))
    serial.git(owner_repo, "add", "--all")
    date = plan["commit_body"]["author"]["date"]
    env = {**os.environ, "GIT_AUTHOR_NAME": "CostFlow owner", "GIT_COMMITTER_NAME": "CostFlow owner",
        "GIT_AUTHOR_EMAIL": "justintanghx@users.noreply.github.com",
        "GIT_COMMITTER_EMAIL": "justintanghx@users.noreply.github.com",
        "GIT_AUTHOR_DATE": date, "GIT_COMMITTER_DATE": date}
    subprocess.run(["git", "-c", "commit.gpgsign=false", "commit", "-qm", "Install reviewed fixed internal signing entry"],
                   cwd=owner_repo, env=env, check=True, timeout=30)
    assert serial.git(owner_repo, "rev-parse", "HEAD") == plan["candidate"]["commit"]
    assert not serial.git(owner_repo, "status", "--porcelain")
    code = r'''
import json,sys
from pathlib import Path
from scripts import cloud_fixed_signing_runtime as runtime
documents=Path(sys.argv[1]);authority=runtime.load(documents/'authority.json');policy=runtime.load(Path('scripts/cloud_fixed_signing_policy.json'))
context={'repository':runtime.fixed.DESTINATION,'event':'workflow_dispatch','actor':'justintanghx','triggering_actor':'justintanghx',
 'attempt':1,'workflow_sha':authority['workflow_sha'],'approved_workflow_sha':authority['workflow_sha'],
 'ref':'refs/tags/'+runtime.fixed.REF,'implementation':runtime.git_identity(Path.cwd())}
runtime.check_authority(policy,authority,context,runtime.gate._sha256(Path('scripts/cloud_fixed_signing_policy.json')))
assert runtime.gate._sha256(documents/'native-permission.json')==authority['native_rehearsal_authorization_sha256']
assert runtime.gate._sha256(documents/'zero-spend-allocation.json')==authority['approval_template']['signing']['zero_spend_sha256']
assert runtime.fixed.REF=='costflow-signing-fixed-v5'
print(json.dumps({'actual_later_artifact_runtime_authority_passed':True,'same_frozen_commit':authority['workflow_sha'],'native_qualified':False}))
'''
    result = subprocess.run([sys.executable, "-B", "-c", code, str(tmp_path / "artifact-authority")],
        cwd=owner_repo, env={**os.environ, "APPROVED_FIXED_AUTHORIZATION_BATCH": "6" * 64},
        capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stdout + result.stderr
    (tmp_path / "later-artifact-runtime-receipt.json").write_text(result.stdout)
    baseline["entries"]["json.py"] = {"mode": "100644", "sha": "9" * 40}
    baseline["tree"] = installer.tree_id(baseline["entries"])
    baseline_path.write_bytes(installer.encoded(baseline))
    with pytest.raises(installer.Error, match="INSTALL_IMPORT"):
        installer.control_rebind_plan(packet["root"], installer.sha256(manifest_path.read_bytes()),
            baseline_path, installer.sha256(baseline_path.read_bytes()), archive, tmp_path / "blocked-plan",
            "6" * 64, "7" * 64, 1160)

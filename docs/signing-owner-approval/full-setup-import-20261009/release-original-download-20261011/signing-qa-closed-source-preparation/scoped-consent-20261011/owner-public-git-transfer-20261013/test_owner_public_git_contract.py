"""Owner review-only Git steps and original public consumers; inert HTTP, no native work."""
import ast
import base64
import datetime as dt
import importlib.util
import json
import re
import socket
import subprocess
from pathlib import Path
from types import ModuleType

import pytest
import yaml

HERE = Path(__file__).parent
PACKET = HERE.parent
PROJECT = next(p for p in HERE.parents if (p/'scripts/cloud_dev.py').is_file())
OWNER_PATH = HERE/'candidate/owner-public-git-delivery.py'
QA_PATH = PACKET/'candidate/scripts/stage_derived_owner_inputs.py'
LEGACY_PATH = PACKET/'git-public-tool-transfer-20261012/public_supplier_before_c15.py.txt'
legacy = ModuleType('owner_original_public_supplier')
exec(compile(LEGACY_PATH.read_bytes(), '<owner-original-public-supplier>', 'exec'), legacy.__dict__)
spec = importlib.util.spec_from_file_location('owner_git_candidate', OWNER_PATH)
owner = importlib.util.module_from_spec(spec); spec.loader.exec_module(owner)
spec = importlib.util.spec_from_file_location('owner_inert_fixture_source', PACKET/'git-public-tool-transfer-20261012/test_git_public_tools.py')
fixture_source = importlib.util.module_from_spec(spec); spec.loader.exec_module(fixture_source)


@pytest.fixture(autouse=True)
def no_external_effects(monkeypatch):
    def deny(*args, **kwargs): raise AssertionError('Network/subprocess/native/DB execution forbidden')
    monkeypatch.setattr(socket,'socket',deny); monkeypatch.setattr(socket,'create_connection',deny)
    monkeypatch.setattr(subprocess,'run',deny); monkeypatch.setattr(subprocess,'Popen',deny)


def fetch(f, *, owner_preparation=True):
    return owner.git_public_tools(f.env,f.owner,f.http,transport=f,clock=f.clock,now=f.now,owner_preparation=owner_preparation)


def staging_code(step):
    assert step['shell']=='pwsh'
    assert step['env']=={'OWNER_VERIFIED_PYTHON':'${{ steps.python.outputs.python-path }}'}
    match=re.fullmatch(r"\$ErrorActionPreference = 'Stop'\n"
        r"if \(-not \$env:OWNER_VERIFIED_PYTHON\) \{ throw 'OWNER_EXISTING_VERIFIED_PYTHON_BINDING_PENDING' \}\n"
        r"\$source = @'\n(?P<code>.*\n)'@\n"
        r"& \$env:OWNER_VERIFIED_PYTHON -I -B -c \$source\n"
        r"if \(\$LASTEXITCODE -ne 0\) \{ exit \$LASTEXITCODE \}\n",step['run'],re.DOTALL)
    assert match is not None, 'Python must be called inside pwsh with a scalar path and unchanged flags/source'
    return match['code']


def original_profile(f, *, assembly=False):
    value = {key:False for key in legacy.AUTHORITY_FLAGS}
    value.update(promotion_allowed=False,pending=[],stage={'commit':'1241e3a0d85fd937d9dcf4255c3b6ffed3810b41','ref':'refs/tags/inert-owner-test'})
    if assembly:
        signing=f.root.parent/'signing-entry';(signing/'scripts/public').mkdir(parents=True)
        ca=b'inert-public-CA-bytes';(signing/'scripts/public/costflow_ca.cer').write_bytes(ca)
        root=f.root.parent/'public-container'/'fixed-layout'
        (f.owner/'scripts').mkdir()
        code={}
        for name in ('cloud_inno_compiler_lock.json','cloud_inno_extract_windows_lock.json'):
            raw=(PROJECT/'scripts'/name).read_bytes();(f.owner/'scripts'/name).write_bytes(raw);code['scripts/'+name]=legacy.sha(raw)
        lock=json.loads((f.owner/'scripts/cloud_inno_extract_windows_lock.json').read_bytes())
        row=next(r for r in lock['members'] if r['path']=='innoextract.exe')
        value.update(implementation={'code':code},signer={'root_sha256':legacy.sha(ca)},assembly={
            'compiler_root':str(root/'compiler'),'extractor':{'path':str(root/'extractor/innoextract.exe'),'bytes':row['bytes'],'sha256':row['sha256']},
            'ca':{'path':str(root/'ca/costflow_ca.cer'),'bytes':len(ca),'sha256':legacy.sha(ca)}})
        return value,signing,root
    return value


def test_original_consumers_and_existing_git_io_unchanged():
    assert LEGACY_PATH.stat().st_size==20257 and legacy.sha(LEGACY_PATH.read_bytes())=='2585e23eea3b5564f1761ae293afe162f2977640bebb4790b0497994556133c8'
    before={n.name:n for n in ast.parse(LEGACY_PATH.read_bytes()).body if isinstance(n,ast.FunctionDef) and n.name!='main'}
    after={n.name:n for n in ast.parse(OWNER_PATH.read_bytes()).body if isinstance(n,ast.FunctionDef)}
    assert all(ast.dump(n,include_attributes=False)==ast.dump(after[name],include_attributes=False) for name,n in before.items())
    qa={n.name:n for n in ast.parse(QA_PATH.read_bytes()).body if isinstance(n,ast.FunctionDef)}
    for name in ('git_public_get','git_public_metadata','load_public_git_http'):
        assert ast.dump(after[name],include_attributes=False)==ast.dump(qa[name],include_attributes=False)
    assert owner.GIT_PUBLIC_CONTROLLER==('b47a51d7d55ab2076c6fd3fd6ac43d36baf29c49','0d0fe87f3578c994647279b5f5654d7b5395bdd7')


def test_actual_fragment_uses_existing_interpreter_and_reconstructs_source_external_helper(tmp_path,monkeypatch):
    runtime=tmp_path/'runner';runtime.mkdir();work=tmp_path/'work';(work/'owner-code').mkdir(parents=True);(work/'signing-entry').mkdir()
    monkeypatch.setenv('RUNNER_TEMP',str(runtime));monkeypatch.setenv('GITHUB_WORKSPACE',str(work))
    steps=yaml.safe_load((HERE/'candidate/owner-public-git.steps.yml').read_text())
    assert isinstance(steps,list) and len(steps)==6
    for step in steps:
        assert len(step.get('run',''))<=21000 and 'id' not in step and 'uses' not in step
        if step is not steps[-1]:
            exec(compile(staging_code(step),'<actual-owner-review-step>','exec'),{})
    emitted=runtime/'costflow-owner-public-git-delivery.py'
    assert emitted.read_bytes()==OWNER_PATH.read_bytes() and emitted.is_relative_to(runtime)
    fetch_step=steps[-1]
    assert fetch_step['env']['OWNER_VERIFIED_PYTHON']=='${{ steps.python.outputs.python-path }}'
    assert 'OWNER_EXISTING_VERIFIED_PYTHON_BINDING_PENDING' in fetch_step['run']
    assert 'owner-git-public-tools --owner-root' in fetch_step['run'] and "'owner-code'" in fetch_step['run']
    assert not any('PFX' in k or k.startswith(('SIGNING_','COSTFLOW_SIGNING_')) for k in fetch_step['env'])
    binding=json.loads((HERE/'source-binding.json').read_text())
    assert binding['mode']=='INTEGRATED_DOCS_ONLY_CLOSED_REVIEW' and binding['candidate_fragment']['executable_workflow'] is False
    assert all(binding[k] is False for k in ('approval','execution_authorized','native_qualified','activation_allowed','new_permissions'))


def test_transferred_original_and_complete_workflow_preserve_product_authority_and_original_suffix():
    original=(HERE/'original/cloud-derived-package-owner.disabled.yml').read_bytes()
    candidate=(HERE/'candidate/cloud-derived-package-owner.disabled.yml').read_bytes()
    assert len(original)==19670 and legacy.sha(original)=='7161254f7b39177f9d2c3763edf1368247ccc6b753e19701f1f72948642a1e5e'
    binding=json.loads((HERE/'source-binding.json').read_text())['complete_workflow_candidate']
    assert (binding['bytes'],binding['sha256'])==(len(candidate),legacy.sha(candidate))
    before=yaml.safe_load(original);after=yaml.safe_load(candidate)
    assert {k:v for k,v in before.items() if k!='jobs'}=={k:v for k,v in after.items() if k!='jobs'}
    b=before['jobs']['derived_package'];a=after['jobs']['derived_package']
    assert {k:v for k,v in b.items() if k not in ('steps','env')}=={k:v for k,v in a.items() if k not in ('steps','env')}
    assert a['if']=='${{ false }}' and a['timeout-minutes']==22
    expected=dict(b['env']);del expected['FROZEN_PUBLIC_TOOL_RUN_ID'];del expected['FROZEN_PUBLIC_TOOL_ARTIFACT_NAME']
    expected.update(FROZEN_PUBLIC_TOOL_BUNDLE_BYTES=str(owner.GIT_PUBLIC_BYTES),FROZEN_PUBLIC_TOOL_BUNDLE_SHA256=owner.GIT_PUBLIC_SHA256)
    assert a['env']==expected
    assert a['env']['OWNER_CUSTODY_WIRING_ENABLED']=='false' and a['env']['FROZEN_PUBLIC_TOOL_ROOT']==''
    assert a['env']['FROZEN_RESOURCE_POLICY_JSON']==a['env']['FROZEN_RESOURCE_POLICY_SHA256']==''
    suffix=b'      - name: Public files at the shared fixed layout before input delivery\n'
    assert candidate[candidate.index(suffix):]==original[original.index(suffix):]
    old={s['name']:s for s in b['steps']};new={s['name']:s for s in a['steps']}
    removed='Frozen public compiler and extractor distributions'
    for name,step in old.items():
        if name not in (removed,'Reject unconfigured tool delivery'):assert new[name]==step
    guard=new['Reject unconfigured tool delivery']['run']
    assert 'FROZEN_PUBLIC_TOOL_RUN_ID' not in guard and 'FROZEN_PUBLIC_TOOL_ARTIFACT_NAME' not in guard
    for gate in ('FROZEN_PUBLIC_TOOL_ROOT','FROZEN_PUBLIC_TOOL_BUNDLE_SHA256','FROZEN_PUBLIC_TOOL_BUNDLE_BYTES','SOURCE_READ_SECRET_NAME'):
        assert gate in guard
    supervisor=new['Isolated supervisor; private custody remains separately unconfigured']
    for key in ('ROOT_RUN_ID','ROOT_ARTIFACT_ID','ROOT_ARTIFACT_SHA256'):assert supervisor['env'][key]==old[supervisor['name']]['env'][key]
    assert 'download-artifact@' not in candidate.decode()
    assert before['permissions']==after['permissions']=={'contents':'read','actions':'read'}


def test_complete_workflow_has_bound_delivery_before_unchanged_consumers_and_private_scope():
    workflow=yaml.safe_load((HERE/'candidate/cloud-derived-package-owner.disabled.yml').read_text())
    steps=workflow['jobs']['derived_package']['steps'];names=[s['name'] for s in steps]
    fragment=yaml.safe_load((HERE/'candidate/owner-public-git.steps.yml').read_text())
    begin=names.index(fragment[0]['name']);end=begin+len(fragment)
    assert steps[begin:end]==fragment
    assert names[begin-1]=='Reviewed immutable CostFlow owner source'
    assert names[end]=='Public files at the shared fixed layout before input delivery'
    assert names.index('Exact public Python configuration')<begin
    assert names.index('Remaining time before credential scope')<names.index('Isolated supervisor; private custody remains separately unconfigured')
    assert len({s['id'] for s in steps if 'id' in s})==sum('id' in s for s in steps)
    for step in steps:
        assert len(step.get('run',''))<=21000
        if step in fragment[:-1]:
            ast.parse(staging_code(step))
        assert not any('PFX' in k.upper() or k.upper().startswith(('SIGNING_','COSTFLOW_SIGNING_')) for k in step.get('env',{}))
    assert workflow['jobs']['derived_package']['steps'][0]['run'].count('BATCH_STARTED_UTC=')==1
    assert sum(s.get('run','').count('BATCH_STARTED_UTC=') for s in steps)==1


@pytest.mark.parametrize('python_path',[r'C:\hostedtoolcache\Python\3.13.7\x64\python.exe',
                                      r'C:\hosted tool cache\Python\3.13.7\x64\python.exe'])
def test_runner_literal_command_lookup_rejects_previous_shell_and_pwsh_keeps_full_python_path(python_path):
    # Official runner5f0b3dd: ParseShellOptionString uses Split(" ",2),
    # and ScriptHandler passes the first token literally to WhichUtil.
    # This inert resolver checks the runner boundary; no shell/process is executed.
    available={python_path:python_path,'pwsh':r'C:\Program Files\PowerShell\7\pwsh.exe'}
    def locate(shell_option):
        command=shell_option.split(' ',1)[0]
        if command not in available:raise FileNotFoundError(command)
        return available[command]
    previous='"'+python_path+'" -I -B {0}'
    with pytest.raises(FileNotFoundError):locate(previous)
    fragment=yaml.safe_load((HERE/'candidate/owner-public-git.steps.yml').read_text())
    for step in fragment[:-1]:
        assert locate(step['shell'])==available['pwsh']
        source=staging_code(step)
        # PowerShell call operator receives the scalar env value as one target;
        # it is never embedded in or split by the runner's shell option string.
        native_target={'OWNER_VERIFIED_PYTHON':python_path}['OWNER_VERIFIED_PYTHON']
        arguments=('-I','-B','-c',source)
        assert native_target==python_path and arguments[:3]==('-I','-B','-c')
        assert arguments[3]==source and python_path not in step['shell']
        changed=dict(step,shell=previous)
        with pytest.raises(AssertionError):staging_code(changed)


@pytest.mark.parametrize('key',['COSTFLOW_SIGNING_LEAF_PFX_B64','SIGNING_PASSWORD','PRIVATE_PFX_BYTES'])
def test_private_environment_rejects_before_source_token_or_http(tmp_path,key):
    f=fixture_source.Fixture(tmp_path);f.env[key]='inert-never-read'
    class NoToken(dict):
        def get(self,k,default=None):
            if k=='COSTFLOW_SOURCE_READ_TOKEN':raise AssertionError('Private environment must reject before reading token')
            return super().get(k,default)
    f.env=NoToken(f.env)
    with pytest.raises(owner.WiringError,match='GIT_PRIVATE_ENV'):fetch(f)
    assert f.requests==[]
    public=legacy.public_environment(f.env)
    assert key not in public and 'COSTFLOW_SOURCE_READ_TOKEN' not in public


def test_owner_download_and_original_validation_share_one_preparation_clock(tmp_path):
    f=fixture_source.Fixture(tmp_path);start=(f.start-dt.timedelta(seconds=52)).isoformat();f.env['BATCH_STARTED_UTC']=start;f.delay=6
    proof=fetch(f);assert proof['approval'] is proof['execution_authorized'] is proof['native_qualified'] is False
    assert f.env['BATCH_STARTED_UTC']==start and len(f.requests)==7
    legacy.time_reserve(start,now=f.now())  # Original validation clock:52+6=58, no reset.
    f.t+=3
    with pytest.raises(legacy.WiringError,match='JOB_TIME_RESERVE'):legacy.time_reserve(start,now=f.now())
    assert f.env['BATCH_STARTED_UTC']==start


def test_owner_download_cannot_add_a_fresh60_seconds(tmp_path):
    f=fixture_source.Fixture(tmp_path);f.env['BATCH_STARTED_UTC']=(f.start-dt.timedelta(seconds=52)).isoformat();f.delay=8
    with pytest.raises(owner.WiringError,match='GIT_DEADLINE'):fetch(f)
    assert not (f.root/'costflow-derived-public-delivery').exists() and len([u for u,_ in f.requests if '/git/blobs/' in u])==1


def test_expired_owner_preparation_rejects_before_io_and_qa_default_keeps1170(tmp_path):
    f=fixture_source.Fixture(tmp_path);f.env['BATCH_STARTED_UTC']=(f.start-dt.timedelta(seconds=61)).isoformat()
    with pytest.raises(owner.WiringError,match='GIT_CLOCK'):fetch(f)
    assert f.requests==[]
    proof=fetch(f,owner_preparation=False)
    assert proof['bytes']==17983993 and proof['actions_artifact'] is False


def test_original_materialize_keeps_exact_body_and_bad_hash_rejects(tmp_path):
    f=fixture_source.Fixture(tmp_path);value=original_profile(f)
    raw=('  '+json.dumps(value,ensure_ascii=False)+'\n').encode();encoded=base64.b64encode(raw).decode();digest=legacy.sha(raw)
    signing=tmp_path/'signing-entry';signing.mkdir()
    with pytest.raises(legacy.WiringError,match='PROFILE_HASH'):legacy.materialize(encoded,'0'*64,str(f.root),(f.owner,signing))
    assert not (f.root/'costflow-derived-approval').exists()
    fetch(f)
    target=legacy.materialize(encoded,digest,str(f.root),(f.owner,signing))
    assert target.read_bytes()==raw and all(json.loads(target.read_bytes())[k] is False for k in legacy.AUTHORITY_FLAGS)
    assert not (f.root/'costflow-derived-public-delivery/costflow-public-tool-git-source.json').exists()
    assert (f.root/'costflow-public-tool-git-source.json').exists()


def test_original_disabled_profile_rejects_before_native_validation(tmp_path):
    f=fixture_source.Fixture(tmp_path);value=original_profile(f);raw=json.dumps(value).encode();path=f.root/'profile.json';path.write_bytes(raw)
    env={'SOURCE_READ_SECRET_NAME':legacy.SOURCE_SECRET_NAME,'APPROVED_WORKFLOW_SHA':value['stage']['commit'],
         'GITHUB_WORKFLOW_SHA':value['stage']['commit'],'GITHUB_SHA':value['stage']['commit'],'GITHUB_REF':value['stage']['ref'],
         'GITHUB_REPOSITORY':'justintanghx/CostFlow-Signing','GITHUB_EVENT_NAME':'workflow_dispatch','GITHUB_ACTOR':'justintanghx',
         'GITHUB_TRIGGERING_ACTOR':'justintanghx','GITHUB_RUN_ATTEMPT':'1','GITHUB_ACTIONS':'true','RUNNER_OS':'Windows',
         'RUNNER_ENVIRONMENT':'github-hosted','GITHUB_RUN_ID':'123'}
    with pytest.raises(legacy.WiringError,match='PROFILE_APPROVAL_PENDING'):legacy.validate_inputs(path,legacy.sha(raw),f.owner,f.owner,env)
    assert path.read_bytes()==raw


@pytest.mark.parametrize('changed',[False,True])
def test_git_zip_uses_original_strict_material_consumer_and_owned_cleanup(tmp_path,changed):
    f=fixture_source.Fixture(tmp_path);fetch(f);profile,signing,root=original_profile(f,assembly=True)
    bundle=f.root/'costflow-derived-public-delivery/public-tools.zip';ledger=f.root/'costflow-derived-public-owned.json'
    legacy.stage_material(bundle,owner.GIT_PUBLIC_SHA256,owner.GIT_PUBLIC_BYTES,profile,f.owner,signing,root,ledger)
    declared=json.loads(ledger.read_bytes())['files']
    assert declared and all((Path(row['path']).stat().st_size,legacy.sha(Path(row['path']).read_bytes()))==(row['bytes'],row['sha256']) for row in declared)
    assert json.loads((f.root/'costflow-public-tool-git-source.json').read_bytes())['approval'] is False
    if changed:
        path=Path(declared[0]['path']);path.write_bytes(b'changed-inert-public-data')
        other=Path(declared[-1]['path']);before=other.read_bytes()
        with pytest.raises(legacy.WiringError):legacy.cleanup_material(ledger,str(root),declared)
        assert other.read_bytes()==before and ledger.exists()
    else:
        legacy.cleanup_material(ledger,str(root),declared)
        assert not root.exists() and root.parent.is_dir() and not ledger.exists()
        assert bundle.read_bytes()==f.raw  # The acquisition receipt/ZIP is outside original owned-tool cleanup.

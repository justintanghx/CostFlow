"""Four actual QA readers: old Windows-ctime failure, new success, drift rejection."""
import ast
import hashlib
import importlib.util
import json
import socket
import subprocess
from pathlib import Path

import pytest
import yaml

HERE = Path(__file__).parent
WORKFLOW = '.github/workflows/cloud-signing-prepared.yml'


def module(path, name):
    spec=importlib.util.spec_from_file_location(name,path);value=importlib.util.module_from_spec(spec);spec.loader.exec_module(value)
    return value


metadata=module(HERE/'windows_metadata_fixture.py','qa_windows_metadata')
transport=module(HERE/'git_public_tools_fixture.py','qa_inert_git_transport')


@pytest.fixture(autouse=True)
def no_external_effects(monkeypatch):
    def deny(*args, **kwargs):raise AssertionError('No network, subprocess or native work')
    monkeypatch.setattr(socket,'socket',deny);monkeypatch.setattr(socket,'create_connection',deny)
    monkeypatch.setattr(subprocess,'run',deny);monkeypatch.setattr(subprocess,'Popen',deny)


def read_actual(reader, revision, location, monkeypatch, change=None):
    source=HERE/revision
    if reader == 'git_zip':
        qa=module(source/'scripts/stage_derived_owner_inputs.py','qa_'+revision);monkeypatch.setattr(transport,'g',qa)
        f=transport.Fixture(location);target=f.root/'costflow-derived-public-delivery/public-tools.zip'
        model=metadata.WindowsMetadata(monkeypatch,[target],change);monkeypatch.setattr(qa,'os',model)
        proof=qa.git_public_tools(f.env,f.owner,f.http,transport=f,clock=f.clock,now=f.now)
        assert proof['sha256']==hashlib.sha256(f.raw).hexdigest() and target.read_bytes()==f.raw
        assert proof['approval'] is proof['execution_authorized'] is proof['native_qualified'] is False
        assert model.closed_checked=={target}
        return
    if reader == 'load_bridge':
        qa=module(source/'scripts/qa/exact-run/input_delivery.py','qa_delivery_'+revision)
        target=location/'bridge with spaces.py';target.write_bytes((HERE/'context/exact_run_delivery.py').read_bytes())
        model=metadata.WindowsMetadata(monkeypatch,[target],change);monkeypatch.setattr(qa,'os',model)
        loaded=qa.load_bridge(target)
        assert loaded.__name__=='accepted_qa_bridge' and loaded.CONTROLLER['commit']=='b47a51d7d55ab2076c6fd3fd6ac43d36baf29c49'
        assert model.closed_checked=={target}
        return
    workflow=yaml.safe_load((source/WORKFLOW).read_text());steps=workflow['jobs']['completed_package_qa']['steps']
    root=location/'runner with spaces';root.mkdir();work=location/'workspace with spaces';(work/'source').mkdir(parents=True)
    monkeypatch.setenv('RUNNER_TEMP',str(root));monkeypatch.setenv('GITHUB_WORKSPACE',str(work))
    if reader == 'public_reconstruct':
        final=next(s for s in steps if s.get('name')=='Prepare identical public byte supplier outside the frozen controller')
        prefix='Stage fixed costflow-public-tool-delivery.py part '
    else:
        final=next(s for s in steps if s.get('name','').startswith('Select prior grant '))
        prefix='Stage fixed costflow-qa-input-delivery.py part '
    for step in steps:
        if step.get('name','').startswith(prefix):exec(compile(step['run'],'<actual-fixed-QA-part>','exec'),{})
    targets=sorted(root.glob('*.part-*'));model=metadata.WindowsMetadata(monkeypatch,targets,change)
    tree=ast.parse(final['run']);node=next(n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name=='reconstruct')
    ns={'os':model,'Path':Path,'hashlib':hashlib};exec(compile(ast.Module(body=[node],type_ignores=[]),'<actual-QA-reconstruct>','exec'),ns)
    variable='raw' if reader=='public_reconstruct' else 'raw_input'
    call=next(n.value for n in tree.body if isinstance(n,ast.Assign) and n.targets[0].id==variable)
    expected=source/('scripts/stage_derived_owner_inputs.py' if reader=='public_reconstruct' else 'scripts/qa/exact-run/input_delivery.py')
    result=ns['reconstruct'](*(ast.literal_eval(n) for n in call.args))
    assert result==expected.read_bytes() and model.closed_checked==set(targets)


READERS=('git_zip','public_reconstruct','input_reconstruct','load_bridge')


@pytest.mark.parametrize('reader',READERS)
def test_actual_old_reader_fails_and_corrected_reader_accepts_windows_metadata(tmp_path,reader):
    for revision in ('original','candidate'):
        location=tmp_path/revision;location.mkdir()
        with pytest.MonkeyPatch.context() as mp:
            if revision=='original':
                with pytest.raises((AssertionError,ValueError,RuntimeError)):
                    read_actual(reader,revision,location,mp)
            else:read_actual(reader,revision,location,mp)


@pytest.mark.parametrize('reader',READERS)
@pytest.mark.parametrize('change',[('handle','st_ctime_ns'),('path','st_ino'),('path','st_birthtime_ns')])
def test_corrected_actual_reader_still_rejects_handle_or_closed_path_change(tmp_path,monkeypatch,reader,change):
    with pytest.raises((AssertionError,ValueError,RuntimeError)):
        read_actual(reader,'candidate',tmp_path,monkeypatch,change)


def test_actual_workflow_chunks_rebuild_both_helpers_and_contracts_stay_closed(tmp_path,monkeypatch):
    old=yaml.safe_load((HERE/'original'/WORKFLOW).read_text());new=yaml.safe_load((HERE/'candidate'/WORKFLOW).read_text())
    b=old['jobs']['completed_package_qa'];a=new['jobs']['completed_package_qa']
    assert {k:v for k,v in old.items() if k!='jobs'}=={k:v for k,v in new.items() if k!='jobs'}
    assert {k:v for k,v in b.items() if k!='steps'}=={k:v for k,v in a.items() if k!='steps'}
    assert a['if'] is False and a['permissions']=={'actions':'read'} and new['permissions']=={}
    assert len(a['steps'])==len(b['steps'])
    for before,after in zip(b['steps'],a['steps']):
        assert {k:v for k,v in before.items() if k!='run'}=={k:v for k,v in after.items() if k!='run'}
        assert len(after.get('run',''))<=21000
    monkeypatch.setenv('RUNNER_TEMP',str(tmp_path));monkeypatch.setenv('GITHUB_WORKSPACE',str(tmp_path/'workspace'))
    (tmp_path/'workspace/source').mkdir(parents=True)
    for step in a['steps']:
        if step.get('name','').startswith(('Stage fixed costflow-public-tool-delivery.py part ','Stage fixed costflow-qa-input-delivery.py part ')):
            exec(compile(step['run'],'<actual-QA-staging>','exec'),{})
    final=next(s for s in a['steps'] if s.get('name')=='Prepare identical public byte supplier outside the frozen controller')
    exec(compile(final['run'],'<actual-QA-public-reconstruction>','exec'),{})
    assert (tmp_path/'costflow-public-tool-delivery.py').read_bytes()==(HERE/'candidate/scripts/stage_derived_owner_inputs.py').read_bytes()
    selection=next(s for s in a['steps'] if s.get('name','').startswith('Select prior grant '));tree=ast.parse(selection['run'])
    nodes=[n for n in tree.body if isinstance(n,ast.FunctionDef) or isinstance(n,ast.Assign) and n.targets[0].id=='raw_input']
    ns={'os':__import__('os'),'Path':Path,'hashlib':hashlib};exec(compile(ast.Module(body=nodes,type_ignores=[]),'<actual-QA-input-reconstruction>','exec'),ns)
    assert ns['raw_input']==(HERE/'candidate/scripts/qa/exact-run/input_delivery.py').read_bytes()


def test_original_authority_bodies_owner_packet_and_unrelated_functions_are_immutable():
    baseline=json.loads((HERE/'base-source-binding.json').read_text());packet=HERE.parent;owner=packet/'owner-public-git-transfer-20261013'
    for name,row in baseline['frozen_owner_v2']['files'].items():
        raw=(owner/name).read_bytes();assert (len(raw),hashlib.sha256(raw).hexdigest())==(row['bytes'],row['sha256'])
    for name,row in baseline['all_candidate_json_bodies'].items():
        raw=(packet/'candidate'/name).read_bytes();assert (len(raw),hashlib.sha256(raw).hexdigest())==(row['bytes'],row['sha256'])
    for name,allowed in [('scripts/stage_derived_owner_inputs.py','git_public_tools'),('scripts/qa/exact-run/input_delivery.py','load_bridge')]:
        old={n.name:ast.dump(n,include_attributes=False) for n in ast.parse((HERE/'original'/name).read_bytes()).body if isinstance(n,ast.FunctionDef)}
        new={n.name:ast.dump(n,include_attributes=False) for n in ast.parse((HERE/'candidate'/name).read_bytes()).body if isinstance(n,ast.FunctionDef)}
        assert set(old)==set(new) and all(old[k]==new[k] for k in old if k!=allowed)
    delivery=module(HERE/'candidate/scripts/qa/exact-run/input_delivery.py','bridge_fixed_constants')
    raw=(HERE/'context/exact_run_delivery.py').read_bytes();assert (len(raw),hashlib.sha256(raw).hexdigest())==(delivery.BRIDGE_BYTES,delivery.BRIDGE_SHA256)

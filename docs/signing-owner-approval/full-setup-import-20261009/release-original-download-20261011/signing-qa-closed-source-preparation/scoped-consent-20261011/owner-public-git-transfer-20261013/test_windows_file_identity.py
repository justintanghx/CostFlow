"""Actual closed owner readers with inert Windows path/handle metadata semantics."""
import ast
import hashlib
import importlib.util
import os
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

HERE = Path(__file__).parent
spec = importlib.util.spec_from_file_location('owner_contract_for_identity', HERE/'test_owner_public_git_contract.py')
contract = importlib.util.module_from_spec(spec)
spec.loader.exec_module(contract)
no_external_effects = contract.no_external_effects
PATH_CTIME = 1791853446186472000
HANDLE_CTIME = 1791853446187463800


class WindowsMetadata:
    """Same real inert file; Windows creation-vs-change timestamps and optional drift."""
    name = 'nt'

    def __init__(self, monkeypatch, targets, change=None):
        self.targets = set(targets)
        self.change = change
        self.reads = {}
        self.fds = {}
        self.closed_checked = set()
        self.real_stat = Path.stat
        self.real_fstat = os.fstat
        monkeypatch.setattr(Path, 'stat', lambda path, **kwargs: self.path_stat(path, **kwargs))

    def __getattr__(self, name):
        return getattr(os, name)

    def row(self, value, ctime):
        fields = {key:getattr(value,key) for key in dir(value) if key.startswith('st_')}
        fields.update(st_ctime_ns=ctime, st_birthtime_ns=PATH_CTIME, st_file_attributes=0)
        return SimpleNamespace(**fields)

    def path_stat(self, path, **kwargs):
        value = self.real_stat(path, **kwargs)
        if path not in self.targets:
            return value
        row = self.row(value, PATH_CTIME)
        if self.reads.get(path, 0) >= 2:
            with pytest.raises(OSError):
                self.real_fstat(self.fds[path])  # Post-read path checks must occur after close.
            self.closed_checked.add(path)
            if self.change and self.change[0] == 'path':
                key = self.change[1]
                setattr(row, key, getattr(row, key)+1)
        return row

    def fstat(self, fd):
        value = self.real_fstat(fd)
        path = Path(os.readlink(f'/proc/self/fd/{fd}'))
        if path not in self.targets:
            return value
        row = self.row(value, HANDLE_CTIME)
        if value.st_size:  # Initial exclusive writer sample precedes writing the ZIP.
            self.reads[path] = self.reads.get(path, 0)+1
            self.fds[path] = fd
            if self.reads[path] == 2 and self.change and self.change[0] == 'handle':
                key = self.change[1]
                setattr(row, key, getattr(row, key)+1)
        return row


def reconstruction(tmp_path, monkeypatch, change=None, damage=None):
    runtime=tmp_path/'runner with spaces';runtime.mkdir()
    work=tmp_path/'workspace with spaces';(work/'owner-code').mkdir(parents=True);(work/'signing-entry').mkdir()
    monkeypatch.setenv('RUNNER_TEMP',str(runtime));monkeypatch.setenv('GITHUB_WORKSPACE',str(work))
    steps=yaml.safe_load((HERE/'candidate/owner-public-git.steps.yml').read_text())
    for step in steps[:4]:
        exec(compile(contract.staging_code(step),'<actual-staging-part>','exec'),{})
    parts=sorted(runtime.glob('*.part-*'))
    if damage == 'hash':
        body=parts[0].read_bytes();parts[0].write_bytes(bytes([body[0]^1])+body[1:])
    elif damage == 'link':
        original=parts[0];replacement=runtime/'inert-link-target';replacement.write_bytes(original.read_bytes())
        original.unlink();original.symlink_to(replacement)
    semantics=WindowsMetadata(monkeypatch,parts,change)
    code=contract.staging_code(steps[4]);node=next(n for n in ast.parse(code).body if isinstance(n,ast.FunctionDef) and n.name=='reconstruct')
    ns={'os':semantics,'Path':Path,'hashlib':hashlib}
    exec(compile(ast.Module(body=[node],type_ignores=[]),'<actual-reconstruct-function>','exec'),ns)
    raw=(HERE/'candidate/owner-public-git-delivery.py').read_bytes()
    rows=[(p.name,p.stat().st_size,hashlib.sha256(p.read_bytes()).hexdigest()) for p in parts]
    # Use the actual emitted declaration so tampering cannot become an expected hash.
    assignment=next(n for n in ast.parse(code).body if isinstance(n,ast.Assign) and n.targets[0].id=='raw')
    declaration=ast.literal_eval(assignment.value.args[0]);assert len(declaration)==len(rows)
    result=ns['reconstruct'](declaration,len(raw),hashlib.sha256(raw).hexdigest())
    return result,semantics


@pytest.mark.parametrize('reader',['reconstruct','git_zip'])
def test_actual_readers_accept_reported_ctime_difference_and_check_closed_paths(tmp_path,monkeypatch,reader):
    assert PATH_CTIME != HANDLE_CTIME
    if reader == 'reconstruct':
        result,semantics=reconstruction(tmp_path,monkeypatch)
        assert result==(HERE/'candidate/owner-public-git-delivery.py').read_bytes()
        assert len(semantics.closed_checked)==4
    else:
        f=contract.fixture_source.Fixture(tmp_path)
        target=f.root/'costflow-derived-public-delivery/public-tools.zip'
        semantics=WindowsMetadata(monkeypatch,[target]);monkeypatch.setattr(contract.owner,'os',semantics)
        proof=contract.fetch(f)
        assert target.read_bytes()==f.raw and proof['sha256']==hashlib.sha256(f.raw).hexdigest()
        assert semantics.closed_checked=={target}
        assert proof['approval'] is proof['execution_authorized'] is proof['native_qualified'] is False


@pytest.mark.parametrize('reader',['reconstruct','git_zip'])
@pytest.mark.parametrize('change',[('handle','st_ctime_ns'),('path','st_ctime_ns'),
                                    ('path','st_ino'),('path','st_birthtime_ns')])
def test_actual_readers_reject_handle_change_or_closed_path_drift(tmp_path,monkeypatch,reader,change):
    if reader == 'reconstruct':
        with pytest.raises(AssertionError):reconstruction(tmp_path,monkeypatch,change)
    else:
        f=contract.fixture_source.Fixture(tmp_path);target=f.root/'costflow-derived-public-delivery/public-tools.zip'
        semantics=WindowsMetadata(monkeypatch,[target],change);monkeypatch.setattr(contract.owner,'os',semantics)
        with pytest.raises(contract.owner.WiringError):contract.fetch(f)
        assert not (f.root/'costflow-public-tool-git-source.json').exists()


@pytest.mark.parametrize('damage',['hash','link'])
def test_actual_reconstruction_still_rejects_hash_damage_or_link(tmp_path,monkeypatch,damage):
    with pytest.raises(AssertionError):reconstruction(tmp_path,monkeypatch,damage=damage)


def test_both_actual_identity_functions_use_common_fields_and_keep_ctime_snapshots():
    steps=yaml.safe_load((HERE/'candidate/owner-public-git.steps.yml').read_text())
    reconstruct=next(n for n in ast.parse(contract.staging_code(steps[4])).body if isinstance(n,ast.FunctionDef))
    git=next(n for n in ast.parse((HERE/'candidate/owner-public-git-delivery.py').read_bytes()).body if isinstance(n,ast.FunctionDef) and n.name=='git_public_tools')
    functions=[]
    for parent in (reconstruct,git):
        nodes=[n for n in parent.body if isinstance(n,ast.FunctionDef) and n.name in ('identity','snapshot')]
        ns={'os':SimpleNamespace(name='nt')};exec(compile(ast.Module(body=nodes,type_ignores=[]),'<actual-identity-functions>','exec'),ns);functions.append(ns)
    assert [ast.dump(n,include_attributes=False) for n in reconstruct.body if isinstance(n,ast.FunctionDef) and n.name in ('identity','snapshot')]==[ast.dump(n,include_attributes=False) for n in git.body if isinstance(n,ast.FunctionDef) and n.name in ('identity','snapshot')]
    path=SimpleNamespace(st_dev=4,st_ino=8,st_size=9000,st_mtime_ns=100,st_ctime_ns=PATH_CTIME,st_birthtime_ns=PATH_CTIME)
    handle=SimpleNamespace(**vars(path));handle.st_ctime_ns=HANDLE_CTIME
    def previous(value):
        return (value.st_dev,value.st_ino,value.st_size,value.st_mtime_ns,value.st_ctime_ns)
    assert previous(path)!=previous(handle)
    for ns in functions:
        assert ns['identity'](path)==ns['identity'](handle)
        assert ns['snapshot'](path)!=ns['snapshot'](handle)
        for key in ('st_dev','st_ino','st_size','st_mtime_ns','st_birthtime_ns'):
            changed=SimpleNamespace(**vars(handle));setattr(changed,key,getattr(changed,key)+1)
            assert ns['identity'](path)!=ns['identity'](changed)
        changed=SimpleNamespace(**vars(handle));changed.st_ctime_ns+=1
        assert ns['snapshot'](handle)!=ns['snapshot'](changed)

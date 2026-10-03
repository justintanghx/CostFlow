import copy
import hashlib
import io
import json
import os
import subprocess
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts import phase9_local_dump_restore as mod

MIB = 1024**2
IMAGE = "supabase/postgres@sha256:" + "1" * 64
IMAGE_ID = "sha256:" + "a" * 64
STARTUP = ["docker-entrypoint.sh", "postgres"]
CID = "b" * 64
RUN_ID = "20261003t000000z-synthetic"


def private_json(path, value):
    path.write_text(json.dumps(value))
    path.chmod(0o600)
    return hashlib.sha256(path.read_bytes()).hexdigest()


@pytest.fixture
def inputs(tmp_path, monkeypatch):
    state = tmp_path / "private"
    state.mkdir(mode=0o700)
    dump = state / "decoded.dump"
    dump.write_bytes(b"PGDMP-synthetic-not-a-real-archive")
    dump.chmod(0o600)
    now = datetime.now(UTC)
    precheck = {"schema":"costflow.same_host_restore_resource_observation.v1", "status":"resource_observation",
        "restore_admitted":False, "observed_at":now.isoformat(), "root":{"available_bytes":5*1024**3},
        "memory_bytes":{"MemAvailable":3*1024**3,"SwapFree":204800},
        "local_backup_check":{"selected_daily":{"status":"hash_observation","stat_unchanged":True,"sha256":"e"*64}}}
    precheck_path = state / "precheck.json"
    precheck_sha = private_json(precheck_path, precheck)
    budget = {"schema":"costflow.same_host_diagnostic_budget.v1", "instance_id":"lhins-aj1j9uqu",
        "accepted_decision_reference":"synthetic-budget-approval", "precheck_sha256":precheck_sha,
        "source_dump_sha256":"e"*64,"decoded_dump_sha256":hashlib.sha256(dump.read_bytes()).hexdigest(),
        "decoded_bytes":dump.stat().st_size,"decoded_source_binding_reference":"synthetic-decode-proof",
        "image":IMAGE,"image_id":IMAGE_ID,"memory_mib":512,"pgdata_tmpfs_mib":128,
        "image_startup_sha256":mod._diagnostic_startup_digest(STARTUP),
        "production_memory_reserve_bytes":512*MIB,"helper_memory_reserve_bytes":128*MIB,
        "production_root_reserve_bytes":512*MIB,"additional_root_peak_bytes":dump.stat().st_size+4*MIB,
        "swap_free_floor_bytes":204800,"docker_root_dir":"/var/lib/docker","timeout_seconds":60,
        "isolated_image_startup_qualification_reference":"synthetic-startup-contract",
        "controller_loss_cleanup_qualification_reference":"synthetic-supervisor-contract"}
    budget_path = state / "budget.json"
    budget_sha = private_json(budget_path, budget)
    monkeypatch.setattr(mod,"DIAGNOSTIC_STATE",state)
    monkeypatch.setattr(mod,"_diagnostic_capacity",lambda:(3*1024**3,5*1024**3,204800))
    storage_check = getattr(mod, "_diagnostic_storage_binding", None)
    monkeypatch.setattr(mod, "_diagnostic_storage_binding", lambda **_: (("synthetic-root", 1, 1),), raising=False)
    # Fake Docker orchestration runs in this non-root executor. Map only the
    # synthetic UID namespace; preserve real inode/link/mode/size/ns timestamps.
    # This supplies no native root/PG/process qualification.
    original_stat,original_fstat = os.stat,os.fstat
    fixture_uid = os.geteuid()
    root_info = original_stat('/')

    def as_root(info):
        values = {key:getattr(info,key) for key in dir(info) if key.startswith('st_')}
        if info.st_uid == fixture_uid or (info.st_dev,info.st_ino)==(root_info.st_dev,root_info.st_ino):
            values['st_uid'] = 0
        return SimpleNamespace(**values)

    monkeypatch.setattr(mod.os,'geteuid',lambda:0)
    monkeypatch.setattr(mod.os,'stat',lambda *a,**kw:as_root(original_stat(*a,**kw)))
    monkeypatch.setattr(mod.os,'fstat',lambda *a,**kw:as_root(original_fstat(*a,**kw)))
    return dict(state=state,dump=dump,precheck=precheck,precheck_path=precheck_path,budget=budget,budget_path=budget_path,budget_sha=budget_sha,
                storage_check=storage_check)


class Docker:
    def __init__(self, inputs, failure=None):
        self.inputs,self.failure,self.calls = inputs,failure,[]
        self.created = False

    def __call__(self, command, **kwargs):
        assert command[:2] == ["docker","--config"]
        assert command[3:5] == ["--host","unix:///var/run/docker.sock"]
        assert Path(command[2]).is_dir() and not list(Path(command[2]).iterdir())
        argv = ["docker",*command[5:]]
        self.calls.append(argv)
        assert kwargs.get("env") == {"PATH":"/usr/bin:/bin","LANG":"C","LC_ALL":"C"}
        stdout,stderr,code = "","",0
        if argv[1] == "info":
            stdout = "/var/lib/docker\n"
        elif argv[1:3] == ["image","inspect"]:
            stdout = (IMAGE_ID if argv[4] == "{{.Id}}" else json.dumps([IMAGE]) if argv[4] == "{{json .RepoDigests}}"
                      else json.dumps({"Entrypoint":[STARTUP[0]],"Cmd":STARTUP[1:]}) if argv[4] == "{{json .Config}}" else "null")
        elif argv[1] == "run":
            self.created = True
            if self.failure == "create_timeout":
                raise subprocess.TimeoutExpired(argv,10)
            stdout = "malformed" if self.failure == "create_bad_id" else CID
        elif argv[1:3] == ["inspect","--format"]:
            if argv[3] == mod.IDENTITY_FORMAT:
                stdout = f"{CID}|/{mod.CONTAINER_PREFIX}{RUN_ID}|{IMAGE_ID}|{RUN_ID}|{self.inputs['budget']['decoded_dump_sha256']}"
                if self.failure == "identity":
                    stdout = "unverified"
            elif argv[3] == "{{json .}}":
                tmpfs = {"/var/lib/postgresql/data":"rw,nosuid,nodev,size=128m","/tmp":"rw,nosuid,nodev,noexec,size=16m",
                         "/run":"rw,nosuid,nodev,size=16m","/etc/postgresql-custom":"rw,nosuid,nodev,size=16m"}
                host = {"NetworkMode":"none","ReadonlyRootfs":True,"Privileged":False,"PidMode":"","IpcMode":"private",
                        "UTSMode":"","UsernsMode":"","RestartPolicy":{"Name":"no"},"Tmpfs":tmpfs}
                if self.failure == "network":
                    host["NetworkMode"] = "bridge"
                stdout = json.dumps({"HostConfig":host,"Mounts":[{"Type":"bind","Source":str(self.inputs['dump']),
                    "Destination":"/restore/input.dump","RW":False}],"Config":{"Env":["PGDATA=/var/lib/postgresql/data"],
                    "Entrypoint":["/usr/bin/timeout"],"Cmd":["--signal=TERM","--kill-after=5s","60s",*STARTUP]},
                    "NetworkSettings":{"Ports":{"5432/tcp":None}}})
            else:
                stdout = f"{512*MIB}|{512*MIB}|1000000000|256|none"
        elif argv[1] == "exec" and "psql" in argv:
            stdout = "t" if "select rolsuper" in argv[-1] else json.dumps({"server_version_num":150008,"role_count":17,
                        "schema_count":8,"table_count":43,"row_count":123,"extension_count":9})
        elif argv[1] == "exec" and "pg_restore" in argv and self.failure == "missing_role":
            code,stderr = 1,'pg_restore: ERROR: role "PRIVATE_ROLE_NAME" does not exist; PRIVATE_ROW_VALUE'
        elif argv[1] == "rm" and self.failure == "cleanup":
            code = 1
        return subprocess.CompletedProcess(command,code,stdout=stdout,stderr=stderr)


def run(inputs, runner, *, apply=True, output_name="evidence.json"):
    output = io.StringIO()
    args = ["--same-host-diagnostic","--dump",str(inputs['dump']),"--budget-json",str(inputs['budget_path']),
            "--expected-budget-sha256",inputs['budget_sha'],"--precheck-json",str(inputs['precheck_path']),
            "--json-out",str(inputs['state']/output_name)]
    if apply:
        args.append("--apply")
    code = mod.main(args,runner=runner,run_id_factory=lambda:RUN_ID,secret_factory=lambda:"synthetic-secret",
                    sleeper=lambda _:None,environ={},stdout=output)
    return code,json.loads(output.getvalue())


def test_plan_no_docker_with_root_free_below_deploy_floor(inputs):
    def forbidden(*_,**__):
        pytest.fail("plan calls no Docker")
    code,record = run(inputs,forbidden,apply=False)
    assert code == 0 and record['status'] == 'planned'
    assert record['resource_admission']['deployment_floors_used_as_restore_gate'] is False
    assert not list(inputs['state'].glob('attempt-*'))


def test_unbudgeted_docker_filesystem_blocks_before_container_creation(inputs, monkeypatch):
    monkeypatch.setattr(mod, "_diagnostic_storage_binding", inputs['storage_check'])
    original_stat = mod.os.stat
    root_info = original_stat('/')

    def other_filesystem(path, *args, **kwargs):
        if str(path) == '/var/lib/docker':
            facts = {key: getattr(root_info, key) for key in dir(root_info) if key.startswith('st_')}
            facts['st_dev'] += 1
            return SimpleNamespace(**facts)
        return original_stat(path, *args, **kwargs)

    monkeypatch.setattr(mod.os, 'stat', other_filesystem)
    docker = Docker(inputs)
    code, record = run(inputs, docker)
    assert code == 2 and record['error_code'] == 'diagnostic_storage_not_bound_to_root_budget'
    assert not docker.created


def test_storage_change_during_creation_still_cleans_only_owned_container(inputs, monkeypatch):
    docker = Docker(inputs)

    def changing_store(command, **kwargs):
        result = docker(command, **kwargs)
        if command[5] == 'run':
            monkeypatch.setattr(mod, '_diagnostic_storage_binding', lambda **_: (("changed-store", 2, 2),))
        return result

    code, record = run(inputs, changing_store)
    assert code == 2 and record['error_code'] == 'diagnostic_storage_binding_changed'
    assert record['cleanup'] == 'passed'
    assert docker.calls[-1] == ['docker', 'rm', '--force', CID]


def test_synthetic_success_closed_budget_network_none_no_logs_preserve_acl_and_owned_cleanup(inputs):
    docker = Docker(inputs)
    code,record = run(inputs,docker)
    assert code == 0 and record['status'] == 'database_diagnostic_passed'
    assert record['complete_recovery_qualified'] is False and record['application_restore_qualified'] is False
    creation = next(c for c in docker.calls if c[1] == 'run')
    assert creation[creation.index('--network')+1] == 'none' and '--publish' not in creation
    assert creation[creation.index('--log-driver')+1] == 'none' and '--log-opt' not in creation
    assert '--read-only' in creation and '--pull' in creation and creation[creation.index('--pull')+1] == 'never'
    assert creation[creation.index('--entrypoint')+1] == '/usr/bin/timeout'
    assert creation[-5:] == ['--signal=TERM','--kill-after=5s','60s',*STARTUP]
    restore = next(c for c in docker.calls if 'pg_restore' in c)
    assert '--no-owner' not in restore and '--no-acl' not in restore
    assert not any(c[1] in ('logs','port','pull') for c in docker.calls)
    assert docker.calls[-1] == ['docker','rm','--force',CID]
    assert record['cleanup'] == 'passed' and record['attempt_reserved'] is True
    assert list(inputs['state'].glob('attempt-*'))
    assert os.stat(inputs['state']/'evidence.json').st_mode & 0o777 == 0o600
    second,_ = run(inputs,Docker(inputs),output_name='again.json')
    assert second == 2


@pytest.mark.parametrize('failure,expected',[
    ('create_timeout','command_timed_out'),('create_bad_id','container_id_invalid'),
    ('network','diagnostic_isolation_mismatch'),('missing_role','diagnostic_restore_failed_missing_role')])
def test_failures_are_visible_sanitized_and_find_only_owned_created_container(inputs,failure,expected):
    docker = Docker(inputs,failure)
    code,record = run(inputs,docker)
    assert code == 2 and record['error_code'] == expected and record['cleanup'] == 'passed'
    assert 'PRIVATE' not in json.dumps(record)
    assert docker.calls[-1] == ['docker','rm','--force',CID]


@pytest.mark.parametrize('failure',['identity','cleanup'])
def test_unverified_cleanup_never_success(inputs,failure):
    docker = Docker(inputs,failure)
    code,record = run(inputs,docker)
    assert code == 2 and record['error_code'] == 'diagnostic_cleanup_unverified'
    if failure == 'identity':
        assert not any(c[1] == 'rm' for c in docker.calls)


@pytest.mark.parametrize('change',[
    {'accepted_decision_reference':None},{'helper_memory_reserve_bytes':0},{'memory_mib':True},
    {'pgdata_tmpfs_mib':512},{'additional_root_peak_bytes':1},{'source_dump_sha256':'0'*64},
    {'docker_root_dir':'/production/data'},{'memory_mib':2048}])
def test_missing_or_invalid_complete_budget_fails(inputs,change):
    value = copy.deepcopy(inputs['budget'])
    value.update(change)
    with pytest.raises(mod.RestoreFailure):
        mod._diagnostic_budget(value,inputs['precheck'],now=datetime.now(UTC))


def test_stale_precheck_and_production_reserve_breach(inputs,monkeypatch):
    stale = copy.deepcopy(inputs['precheck'])
    stale['observed_at'] = (datetime.now(UTC)-timedelta(minutes=6)).isoformat()
    with pytest.raises(mod.RestoreFailure,match='stale'):
        mod._diagnostic_budget(inputs['budget'],stale,now=datetime.now(UTC))
    docker = Docker(inputs)
    monkeypatch.setattr(mod,'_diagnostic_capacity',lambda:(64*MIB,5*1024**3,204800))
    code,record = run(inputs,docker)
    assert code == 2 and not docker.created and record['error_code'] == 'diagnostic_live_headroom_insufficient'


@pytest.mark.parametrize('unsafe',['symlink','hardlink','public','oversize'])
def test_decision_record_unsafe_file_rejected(tmp_path,unsafe):
    path = tmp_path/'record.json'
    private_json(path,{'hello':'world'})
    if unsafe == 'symlink':
        target = tmp_path/'target.json'
        path.rename(target)
        path.symlink_to(target)
    elif unsafe == 'hardlink':
        os.link(path,tmp_path/'alias')
    elif unsafe == 'public':
        path.chmod(0o644)
    else:
        path.write_bytes(b' ' * 16385)
    with pytest.raises(mod.RestoreFailure):
        mod._diagnostic_record(path)


def test_actual_local_subprocess_output_limit_and_timeout_are_bounded(tmp_path):
    kwargs=dict(private_dir=tmp_path,check_capacity=lambda:None,env={'PATH':'/usr/bin:/bin'},timeout=1)
    with pytest.raises(mod.RestoreFailure,match='output_limit'):
        mod._diagnostic_run(['/usr/bin/python3','-c','import os; os.write(1,b"x"*100000)'],**kwargs)
    with pytest.raises(mod.RestoreFailure,match='timed_out'):
        mod._diagnostic_run(['/usr/bin/python3','-c','import time; time.sleep(3)'],**kwargs)


@pytest.mark.parametrize('argv', [[], ['postgres\nPRIVATE'], ['/entrypoint', None], ['x' * 513], ['x'] * 33])
def test_intrinsic_expiry_startup_rejects_unbounded_or_nonliteral_image_argv(argv):
    with pytest.raises(mod.RestoreFailure, match='startup_unverified'):
        mod._diagnostic_startup_digest(argv)


def test_image_startup_digest_mismatch_blocks_before_create(inputs):
    inputs['budget']['image_startup_sha256'] = '0' * 64
    inputs['budget_sha'] = private_json(inputs['budget_path'], inputs['budget'])
    docker = Docker(inputs)
    code, record = run(inputs, docker)
    assert code == 2 and record['error_code'] == 'diagnostic_image_startup_unverified'
    assert docker.created is False


def unfinished_attempt(inputs):
    # Synthetic interrupted reservation, not a production ledger reset.
    path = inputs['state'] / f"attempt-{inputs['budget_sha']}.json"
    private_json(path, {'schema':'costflow.same_host_diagnostic_attempt.v1','budget_sha256':inputs['budget_sha'],
        'run_id':RUN_ID,'state':'reserved_before_container_creation','decoded_basename':inputs['dump'].name})
    with path.open('a') as stream:
        stream.write('\n')
    (inputs['state'] / 'same-host-restore.lock').touch(mode=0o600)
    return path


def cleanup(inputs, runner, *, remove=True):
    output = io.StringIO()
    args = ['--same-host-cleanup','--budget-json',str(inputs['budget_path']),
            '--expected-budget-sha256',inputs['budget_sha'],'--json-out',str(inputs['state']/'cleanup.json')]
    if remove:
        args.append('--remove-owned-decoded')
    code = mod.main(args,runner=runner,stdout=output)
    return code,json.loads(output.getvalue())


def test_interrupted_controller_owned_cleanup_ignores_stale_resource_gate(inputs,monkeypatch):
    path = unfinished_attempt(inputs)
    monkeypatch.setattr(mod,'_diagnostic_capacity',lambda:pytest.fail('cleanup must not require admission'))
    docker = Docker(inputs)
    code,record = cleanup(inputs,docker)
    assert code == 0 and record['status'] == 'owned_cleanup_passed'
    assert record['decoded_cleanup'] == 'verified_owned_decoded_removed' and not inputs['dump'].exists()
    assert docker.calls[-1] == ['docker','rm','--force',CID]
    assert len(path.read_text().splitlines()) == 2


@pytest.mark.parametrize('change',['identity','decoded','links','attempt_path','completed'])
def test_cleanup_unknown_identity_or_changed_private_file_never_succeeds(inputs,change):
    path = unfinished_attempt(inputs)
    if change == 'decoded':
        inputs['dump'].write_bytes(b'PGDMP-PRIVATE-CHANGED')
    elif change == 'links':
        os.link(inputs['dump'],inputs['state']/'alias.dump')
    elif change == 'attempt_path':
        record=json.loads(path.read_text())
        record['decoded_basename']='../private'
        private_json(path,record)
    elif change == 'completed':
        with path.open('a') as stream:
            stream.write('\n{"state":"terminal"}\n')
    docker = Docker(inputs,'identity' if change == 'identity' else None)
    code,record = cleanup(inputs,docker)
    assert code == 2 and record['status'] == 'blocked' and inputs['dump'].exists()
    assert 'PRIVATE' not in json.dumps(record)
    if change in ('identity','attempt_path','completed'):
        assert not any(call[1]=='rm' for call in docker.calls)


def test_pinned_supabase_defaults_exact_public_content_and_private_modes(inputs,monkeypatch):
    base=Path('/workspace/costflow-owner-delivery-20261003/synthetic-image-default-tests')
    base.mkdir(mode=0o700,exist_ok=True)
    state=Path(tempfile.mkdtemp(prefix='defaults-',dir=base))
    monkeypatch.setattr(mod,'DIAGNOSTIC_STATE',state)
    directory=state/'image-defaults'
    directory.mkdir(mode=0o700)
    vendor=mod.ROOT/'deployment/server-reference/vendor/supabase/pg15-image-defaults'
    for relative in mod.SUPABASE_IMAGE_DEFAULTS:
        path=directory/relative
        path.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
        path.write_bytes((vendor/relative).read_bytes())
        path.chmod(0o644)
    observed=mod._diagnostic_image_defaults(mod.SUPABASE_DIAGNOSTIC_IMAGE)
    assert set(observed)==set(mod.SUPABASE_IMAGE_DEFAULTS)
    (directory/'wal-g.conf').write_text('PRIVATE-CHANGED')
    with pytest.raises(mod.RestoreFailure,match='defaults_unverified'):
        mod._diagnostic_image_defaults(mod.SUPABASE_DIAGNOSTIC_IMAGE)

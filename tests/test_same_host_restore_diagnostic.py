import copy
import ctypes
import hashlib
import io
import json
import os
import resource
import signal
import subprocess
import tarfile
import tempfile
import time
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
        if info.st_uid in {fixture_uid, root_info.st_uid}:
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
    state=Path(tempfile.mkdtemp(prefix='costflow-synthetic-image-default-',dir=mod.ROOT.parent))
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


@pytest.fixture
def components(inputs):
    state = inputs["state"]
    def artifact(name, content):
        path = state / name
        path.write_bytes(content)
        path.chmod(0o600)
        return {"path": str(path), "bytes": len(content), "sha256": hashlib.sha256(content).hexdigest()}
    def archive(name, content):
        out = io.BytesIO()
        with tarfile.open(fileobj=out, mode="w", format=tarfile.USTAR_FORMAT) as tar:
            member = tarfile.TarInfo("safe.conf")
            member.size, member.uid, member.gid, member.mode = len(content), 998, 998, 0o600
            tar.addfile(member, io.BytesIO(content))
        row = {"component": name, "name": "safe.conf", "directory": False, "bytes": len(content),
               "uid": 998, "gid": 998, "mode": 0o600, "sha256": hashlib.sha256(content).hexdigest()}
        return artifact(name + ".tar", out.getvalue()), row
    def covered(value):
        return {"sha256": value["sha256"], "bytes": value["bytes"], "readback_verified": True}
    primary = {"path": str(inputs["dump"]), "bytes": inputs["dump"].stat().st_size,
               "sha256": inputs["budget"]["decoded_dump_sha256"]}
    pooler = artifact("pooler.dump", b"PGDMP-synthetic-pooler")
    raw = artifact("globals.raw.sql", b"-- synthetic source globals capture\nCREATE ROLE synthetic_owner NOLOGIN;\n")
    reconciled = artifact("globals.reconciled.sql", b"CREATE ROLE synthetic_owner NOLOGIN;\n")
    oracle_manifest = artifact("business-oracle.json", b'{"independently_captured":true}')
    image_inventory = artifact("images.json", b'{"fixture":true}')
    archives, inventory = {}, []
    for name in ("files", "configuration", "attachments"):
        archives[name], row = archive(name, (name + "-synthetic-private-content").encode())
        inventory.append(row)
    coverage = json.loads((mod.ROOT / "docs/recovery_coverage_manifest.template.json").read_bytes())
    now = datetime.now(UTC)
    coverage["source_fingerprint_sha256"] = "1" * 64
    coverage["capture"].update(started_at=(now-timedelta(seconds=2)).isoformat(), completed_at=now.isoformat(),
        all_writers_quiesced=True, scope_inventory_sha256="2" * 64, quiescence_readback_sha256="3" * 64)
    coverage["databases"] = {"postgres": covered(primary), "_supabase": covered(pooler)}
    coverage["components"] = {name: covered(value) for name, value in archives.items()}
    coverage["components"].update(globals=covered(raw), image_inventory=covered(image_inventory), business_oracle=covered(oracle_manifest))
    for name in coverage["services"]:
        coverage["services"][name] = {"reference": IMAGE, "image_id": IMAGE_ID}
    coverage["oracle"].update(independently_captured=True, canonical_snapshot_sha256="4" * 64,
        business_manifest_sha256=oracle_manifest["sha256"])
    coverage["private_transfer"].update(destination="existing_onedrive", owner_selection_sha256="5" * 64,
        client_side_encrypted=True, separate_key_custody=True, ciphertext={"sha256":"6" * 64,"bytes":1024,"readback_verified":True})
    coverage["retention"].update(existing_policy_sha256="7" * 64,max_bytes=1024**3,max_days=7,quota_verified=True)
    coverage_path = state / "coverage.json"
    coverage_sha = private_json(coverage_path, coverage)
    def oracle(name, source_sha):
        expected = (name.upper() + "\n").encode()
        return {"sql": artifact(name + "-oracle.sql", ("SELECT '" + name + "-oracle';\n").encode()),
                "expected_stdout_sha256": hashlib.sha256(expected).hexdigest(), "source_sha256": source_sha}
    plan = {"schema":"costflow.restore_components.v1","coverage":{"path":str(coverage_path),"sha256":coverage_sha},
        "source_fingerprint_sha256":"1" * 64,"canonical_snapshot_sha256":"4" * 64,"business_manifest_sha256":oracle_manifest["sha256"],
        "globals":{"raw":raw,"reconciled_sql":reconciled,"oracle":oracle("globals", "8" * 64)},
        "databases":{}, "archives":archives,"file_inventory":sorted(inventory,key=lambda row:(row["component"],row["name"])),
        "file_tmpfs_mib":8,"maximum_expanded_file_bytes":1024,"restored_pgdata_peak_bytes":64*MIB,
        "independent_oracles":True,"bootstrap_mapping_review_sha256":"9" * 64,"target_adaptation_sha256":"a" * 64}
    for name, dump in (("postgres",primary),("_supabase",pooler)):
        plan["databases"][name] = {"target":"costflow_restore_"+name.lstrip("_"),"dump":dump,
            "sequence_values":None,
            "metadata_sql":artifact(name.lstrip("_")+"-metadata.sql", b"ALTER DATABASE {target_database} OWNER TO synthetic_owner;\n"),
            "oracle":oracle(name.lstrip("_"), oracle_manifest["sha256"] if name=="postgres" else "b" * 64)}
    path = state / "components.json"
    sha = private_json(path, plan)
    inputs["budget"].update(schema="costflow.same_host_components_budget.v1", components_plan_sha256=sha,
        additional_root_peak_bytes=inputs["dump"].stat().st_size+20*MIB)
    inputs["budget_sha"] = private_json(inputs["budget_path"], inputs["budget"])
    return dict(inputs=inputs, plan=plan, path=path, sha=sha, coverage=coverage, coverage_path=coverage_path)


class ComponentDocker(Docker):
    def __init__(self, components, failure=None):
        super().__init__(components["inputs"], failure)
        self.components, self.files, self.sql_payloads, self.sequences = components, {}, [], {}
        self.oracle_counts, self.sequence_reads, self.executor_reads = {}, 0, 0

    def mounted(self, target):
        rows = sorted(self.components["plan"]["databases"].items())
        return Path(rows[int(target.rsplit("/",1)[1].split(".")[0])][1]["dump"]["path"]).read_bytes()

    def __call__(self, command, **kwargs):
        argv = ["docker", *command[5:]]
        if argv[1] == "exec" and "psql" in argv and "input" in kwargs:
            self.calls.append(argv)
            payload = kwargs["input"]
            self.sql_payloads.append(payload)
            output = b""
            if b"FROM pg_catalog.pg_authid" in payload:
                self.executor_reads += 1
                output = b'[true,true,true,true,true,true,"synthetic-password",null]\n'
                if self.failure == "executor" and len(self.sql_payloads) > 1 or self.failure == "late_executor" and self.executor_reads > 4:
                    output = b'[true,true,false,true,true,true,"synthetic-password",null]\n'
            elif b"pg_catalog.setval" in payload:
                self.sequences[argv[argv.index("-d")+1]] = payload
            elif b"SELECT last_value" in payload:
                self.sequence_reads += 1
                output = b"42|true\n" if self.failure == "sequence" or self.failure == "late_sequence" and self.sequence_reads > 2 else b"41|false\n"
            elif b"-oracle" in payload:
                name = next(name for name in ("globals", "postgres", "supabase") if (name + "-oracle").encode() in payload)
                self.oracle_counts[name] = self.oracle_counts.get(name,0)+1
                output = (name.upper() + "\n").encode()
                if self.failure == "oracle" or self.failure == "late_oracle" and name=="postgres" and self.oracle_counts[name]>1:
                    output = b"mismatch\n"
            return subprocess.CompletedProcess(command, 0, stdout=output, stderr=b"")
        if argv[1] == "exec" and "sh" in argv:
            self.calls.append(argv)
            self.files[argv[-3]] = (kwargs["input"], argv[-2], argv[-1])
            return subprocess.CompletedProcess(command, 0, stdout=b"", stderr=b"")
        if argv[1] == "exec" and "stat" in argv:
            self.calls.append(argv)
            if argv[-1].startswith("/restore/components/"):
                data = self.mounted(argv[-1])
                return subprocess.CompletedProcess(command, 0, stdout=str(len(data)), stderr="")
            data, owner, mode = self.files.get(argv[-1], (b"", "0:0", "700"))
            if self.failure == "directory" and argv[-1] not in self.files:
                mode = "777"
            return subprocess.CompletedProcess(command, 0, stdout=owner.replace(":","|")+"|"+mode+"|"+str(len(data)), stderr="")
        if argv[1] == "exec" and "sha256sum" in argv:
            self.calls.append(argv)
            data = self.mounted(argv[-1]) if argv[-1].startswith("/restore/components/") else self.files[argv[-1]][0]
            digest = "0" * 64 if self.failure == "mounted" and argv[-1].startswith("/restore/components/") else hashlib.sha256(data).hexdigest()
            return subprocess.CompletedProcess(command, 0, stdout=digest+"  "+argv[-1], stderr="")
        if argv[1] == "exec" and "find" in argv:
            self.calls.append(argv)
            names = {"f|"+path.removeprefix("/recovery/") for path in self.files}
            for path in self.files:
                parts = path.removeprefix("/recovery/").split("/")
                names.update("d|"+"/".join(parts[:index]) for index in range(1,len(parts)))
            if self.failure == "extra_tree":
                names.add("f|unexpected")
            return subprocess.CompletedProcess(command, 0, stdout="\n".join(sorted(names)), stderr="")
        if argv[1] == "exec" and "createdb" in argv and self.failure == "collision":
            self.calls.append(argv)
            return subprocess.CompletedProcess(command, 1, stdout="", stderr="already exists")
        if argv[1] == "exec" and "pg_restore" in argv and argv[argv.index("-d")+1].endswith("supabase") and self.failure == "second_db":
            self.calls.append(argv)
            return subprocess.CompletedProcess(command, 1, stdout="", stderr="PRIVATE")
        result = super().__call__(command, **kwargs)
        if argv[1:3] == ["inspect","--format"] and argv[3] == "{{json .}}":
            item = json.loads(result.stdout)
            item["HostConfig"]["Tmpfs"]["/recovery"] = "rw,nosuid,nodev,noexec,size=8m,mode=0700"
            resolved = mod._component_plan(self.components["path"], self.components["sha"], budget=self.inputs["budget"])
            item["Mounts"].extend({"Type":"bind","Source":str(source),"Destination":target,"RW":False} for target,source in resolved["binds"].items())
            result.stdout = json.dumps(item)
        if argv[1] == "ps" and any(arg.startswith("id=") for arg in argv) and self.failure == "absence":
            result.stdout = CID
        return result


def run_components(components, docker, *, apply=True):
    inputs = components["inputs"]
    output = io.StringIO()
    args = ["--same-host-diagnostic","--dump",str(inputs["dump"]),"--budget-json",str(inputs["budget_path"]),
        "--expected-budget-sha256",inputs["budget_sha"],"--precheck-json",str(inputs["precheck_path"]),
        "--json-out",str(inputs["state"]/"component-evidence.json"),"--restore-components",str(components["path"]),
        "--expected-restore-components-sha256",components["sha"]]
    if apply:
        args.append("--apply")
    code = mod.main(args,runner=docker,run_id_factory=lambda:RUN_ID,secret_factory=lambda:"synthetic-secret",sleeper=lambda _:None,environ={},stdout=output)
    return code,json.loads(output.getvalue())


def rebind_components(components):
    components["sha"] = private_json(components["path"], components["plan"])
    inputs = components["inputs"]
    inputs["budget"]["components_plan_sha256"] = components["sha"]
    inputs["budget_sha"] = private_json(inputs["budget_path"], inputs["budget"])


@pytest.fixture
def coordinated_components(components):
    coverage = components["coverage"]
    now = datetime.now(UTC)
    start, boundary, end = now-timedelta(seconds=10), now-timedelta(seconds=9), now-timedelta(seconds=7)
    def stamp(value):
        return value.isoformat()
    capture = {"mode":"coordinated_snapshots", "started_at":stamp(start), "completed_at":stamp(now),
        "maximum_capture_seconds":60, "all_writers_quiesced":False, "scope_inventory_sha256":"2"*64}
    facts = {"common_epoch":{"id_sha256":"c"*64,"boundary_started_at":stamp(boundary),
        "boundary_completed_at":stamp(end),"writers_fenced":True,"transactions_drained":True,"readback_sha256":"d"*64},
        "database_snapshots":{},"sequences":{},
        "globals_control_plane":{"fence_started_at":stamp(start),"fence_released_at":stamp(end),
            "captured_at":stamp(boundary),"metadata_writes_fenced":True,"readback_sha256":"d"*64,
            **{name+"_sha256":coverage["components"][name]["sha256"] for name in ("globals","configuration","image_inventory")}},
        "files":{"mode":"immutable_versioned","common_epoch_sha256":"c"*64,"epoch_established_at":stamp(boundary),
            "files_sha256":coverage["components"]["files"]["sha256"],"attachments_sha256":coverage["components"]["attachments"]["sha256"],"readback_sha256":"d"*64}}
    for index,(name,value) in enumerate(components["plan"]["databases"].items(),1):
        path = components["inputs"]["state"]/(name.lstrip("_")+"-sequences.json")
        sequence_data = {"schema":"costflow.fenced_sequence_values.v1","database":name,
            "sequences":[{"schema":"public","name":"synthetic_seq","last_value":41,"is_called":False}]}
        descriptor = {"path":str(path),"sha256":private_json(path,sequence_data),"bytes":path.stat().st_size}
        value["sequence_values"] = descriptor
        facts["sequences"][name] = {"database":name,"mode":"fenced_capture","common_epoch_sha256":"c"*64,
            "captured_at":stamp(boundary),"artifact":{key:descriptor[key] for key in ("bytes","sha256")}|{"readback_verified":True},
            "restore_policy":"restore_fenced_values_after_dump","restore_policy_sha256":"e"*64,"readback_sha256":"d"*64}
        imported = {"database":name,"snapshot_id_sha256":str(index)*64,"imported_at":stamp(end),
            "completed_at":stamp(now),"artifact_sha256":value["dump"]["sha256"],"import_readback_sha256":"d"*64}
        facts["database_snapshots"][name] = {"database":name,"snapshot_id_sha256":str(index)*64,
            "exported_at":stamp(boundary),"exporter_closed_at":stamp(now-timedelta(seconds=1)),"export_readback_sha256":"d"*64,
            "dump":imported|{"snapshot_option_applied":True},
            "oracle":imported|{"artifact_sha256":coverage["oracle"]["business_manifest_sha256"] if name=="postgres" else value["oracle"]["source_sha256"],
                "independently_captured":True,"imported_before_first_query":True}}
    capture["coordinated"] = facts
    coverage["capture"] = capture
    components["plan"]["coverage"]["sha256"] = private_json(components["coverage_path"],coverage)
    rebind_components(components)
    return components


@pytest.mark.parametrize("failure", [None,"sequence","late_sequence"])
def test_coordinated_sequences_replay_after_dump_and_before_independent_oracle(coordinated_components, failure):
    docker = ComponentDocker(coordinated_components,failure)
    code,record = run_components(coordinated_components,docker)
    assert code == (2 if failure else 0)
    assert any(b"pg_catalog.setval" in payload for payload in docker.sql_payloads)
    assert any(b"SELECT last_value" in payload for payload in docker.sql_payloads)
    if failure=="sequence":
        assert not any("sh" in call for call in docker.calls)
    elif not failure:
        assert record["components"]["databases"]==2
    else:
        assert docker.files and record["status"]=="blocked"
    assert record["cleanup"]=="passed"


@pytest.mark.parametrize("change", ["missing","bytes","extra_field","source_hash","additional_oracle"])
def test_coordinated_sequence_artifact_requires_exact_private_bytes_and_coverage_binding(coordinated_components, change):
    value = coordinated_components["plan"]["databases"]["postgres"]
    if change=="missing":
        value["sequence_values"] = None
    elif change=="bytes":
        value["sequence_values"]["bytes"] += 1
        coordinated_components["coverage"]["capture"]["coordinated"]["sequences"]["postgres"]["artifact"]["bytes"] += 1
        coordinated_components["plan"]["coverage"]["sha256"] = private_json(coordinated_components["coverage_path"],coordinated_components["coverage"])
    elif change=="extra_field":
        value["sequence_values"]["unreviewed"] = True
    elif change=="additional_oracle":
        coordinated_components["plan"]["databases"]["_supabase"]["oracle"]["source_sha256"] = "0"*64
    else:
        value["sequence_values"]["sha256"] = "0"*64
    rebind_components(coordinated_components)
    def forbidden(*_,**__):
        pytest.fail("invalid component preflight must not call Docker")
    code,record = run_components(coordinated_components,forbidden,apply=False)
    assert code==2 and record["status"]=="blocked"


@pytest.mark.parametrize("change", ["legacy","different_plan","stdin_budget"])
def test_component_operation_requires_its_own_exact_budget_before_artifact_io_or_docker(components,change,monkeypatch):
    inputs = components["inputs"]
    if change=="legacy":
        inputs["budget"]["schema"] = "costflow.same_host_diagnostic_budget.v1"
        del inputs["budget"]["components_plan_sha256"]
    elif change=="different_plan":
        inputs["budget"]["components_plan_sha256"] = "0"*64
    else:
        inputs["budget"]["additional_root_peak_bytes"] = inputs["dump"].stat().st_size+4*MIB
    inputs["budget_sha"] = private_json(inputs["budget_path"],inputs["budget"])
    def forbidden(*_,**__):
        pytest.fail("unaccepted component scope must not read artifacts or call Docker")
    monkeypatch.setattr(mod,"_component_plan",forbidden)
    code,record = run_components(components,forbidden,apply=False)
    assert code==2 and record["status"]=="blocked"


@pytest.mark.parametrize("alias", ["CURRENT_USER","CURRENT_ROLE","SESSION_USER","supabase_admin","ALL"])
@pytest.mark.parametrize("kind", ["globals","metadata"])
def test_reviewed_sql_cannot_mutate_bootstrap_executor_through_role_alias(components,alias,kind):
    descriptor = components["plan"]["globals"]["reconciled_sql"] if kind=="globals" else components["plan"]["databases"]["postgres"]["metadata_sql"]
    raw = (("ALTER ROLE "+alias+" NOSUPERUSER;") if kind=="globals" else ("ALTER ROLE "+alias+" IN DATABASE {target_database} SET search_path TO public;")).encode()
    Path(descriptor["path"]).write_bytes(raw)
    descriptor.update(bytes=len(raw),sha256=hashlib.sha256(raw).hexdigest())
    with pytest.raises(mod.RestoreFailure,match="component_sql_rejected"):
        mod._component_sql(descriptor,kind=kind)


def test_database_metadata_can_preserve_named_bootstrap_owner_without_changing_executor(components):
    descriptor = components["plan"]["databases"]["postgres"]["metadata_sql"]
    raw = b"ALTER DATABASE {target_database} OWNER TO supabase_admin; GRANT CONNECT ON DATABASE {target_database} TO supabase_admin;"
    Path(descriptor["path"]).write_bytes(raw)
    descriptor.update(bytes=len(raw),sha256=hashlib.sha256(raw).hexdigest())
    assert mod._component_sql(descriptor,kind="metadata")==raw


@pytest.mark.parametrize("change", [None,"mismatch","missing_scope","extra_budget"])
def test_component_interrupted_attempt_cleanup_binds_new_budget_and_component_hash(components,change):
    inputs = components["inputs"]
    if change=="extra_budget":
        inputs["budget"]["unreviewed"] = True
        inputs["budget_sha"] = private_json(inputs["budget_path"],inputs["budget"])
    path = unfinished_attempt(inputs)
    attempt = json.loads(path.read_bytes())
    if change!="missing_scope":
        attempt["components_plan_sha256"] = "0"*64 if change=="mismatch" else components["sha"]
    path.write_text(json.dumps(attempt)+"\n")
    docker = Docker(inputs)
    code,record = cleanup(inputs,docker,remove=False)
    assert code==(2 if change else 0)
    if change:
        assert not docker.calls
    else:
        assert record["components_plan_sha256"]==components["sha"] and inputs["dump"].exists()
        assert docker.calls[-1]==["docker","ps","-aq","--filter","id="+CID]


def test_component_mode_restores_globals_two_databases_and_private_files_with_independent_readback(components):
    docker = ComponentDocker(components)
    code, record = run_components(components, docker)
    assert code == 0 and record["components"]["databases"] == 2 and record["components"]["file_members"] == 3
    assert record["components"]["startup_or_migrations_run"] is False and record["cleanup"] == "passed"
    assert record["complete_recovery_qualified"] is False
    restores = [call for call in docker.calls if "pg_restore" in call]
    assert len(restores) == 2 and all(not {"--no-owner","--no-acl","--clean","--create"}.intersection(call) for call in restores)
    assert all(call[call.index("-d")+1].startswith("costflow_restore_") for call in restores)
    assert all(path.startswith("/recovery/") for path in docker.files)
    assert all(value[0].endswith(b"-synthetic-private-content") for value in docker.files.values())
    assert b"FROM pg_catalog.pg_authid" in docker.sql_payloads[0] and docker.sql_payloads[1].startswith(b"CREATE ROLE")
    assert all(Path(row["path"]).exists() for row in components["plan"]["archives"].values())
    assert "synthetic-private-content" not in json.dumps(record)


@pytest.mark.parametrize("failure", ["collision","second_db","oracle","absence","identity","cleanup","mounted","executor","extra_tree","directory","late_oracle","late_executor"])
def test_component_failure_is_fail_stop_and_reuses_owned_cleanup(components, failure):
    docker = ComponentDocker(components, failure)
    code, record = run_components(components, docker)
    assert code == 2 and record["status"] == "blocked"
    assert "PRIVATE" not in json.dumps(record)
    if failure == "oracle":
        assert not any("createdb" in call or "pg_restore" in call or "sh" in call for call in docker.calls)
    if failure == "identity":
        assert not any(call[1] == "rm" for call in docker.calls)
    else:
        assert any(call[1] == "rm" for call in docker.calls)


@pytest.mark.parametrize("mutation", ["coverage","missing_db","duplicate_target","raw_change","bootstrap_executor","file_inventory","file_memory","pgdata_peak"])
def test_component_preflight_rejects_drift_before_docker(components, mutation):
    plan = components["plan"]
    if mutation == "coverage":
        plan["globals"]["raw"]["sha256"] = "0" * 64
    elif mutation == "missing_db":
        del plan["databases"]["_supabase"]
    elif mutation == "duplicate_target":
        plan["databases"]["_supabase"]["target"] = plan["databases"]["postgres"]["target"]
    elif mutation == "raw_change":
        Path(plan["globals"]["raw"]["path"]).write_bytes(b"PRIVATE_CHANGED")
    elif mutation == "bootstrap_executor":
        row = plan["globals"]["reconciled_sql"]
        content = b"ALTER ROLE supabase_admin PASSWORD 'PRIVATE_SECRET';"
        Path(row["path"]).write_bytes(content)
        row.update(bytes=len(content),sha256=hashlib.sha256(content).hexdigest())
    elif mutation == "file_inventory":
        plan["file_inventory"].pop()
    elif mutation == "file_memory":
        plan["file_tmpfs_mib"] = 128
    elif mutation == "pgdata_peak":
        plan["restored_pgdata_peak_bytes"] = 129*MIB
    components["sha"] = private_json(components["path"], plan)
    components["inputs"]["budget"]["components_plan_sha256"] = components["sha"]
    components["inputs"]["budget_sha"] = private_json(components["inputs"]["budget_path"], components["inputs"]["budget"])
    def forbidden(*_, **__):
        pytest.fail("invalid components must not invoke Docker")
    code, record = run_components(components, forbidden, apply=False)
    assert code == 2 and record["status"] == "blocked" and "PRIVATE" not in json.dumps(record)


@pytest.mark.parametrize("unsafe", ["traversal","absolute","symlink","hardlink","device","duplicate","pax","file_ancestor","oversize"])
def test_component_tar_validation_uses_one_bounded_parser_and_rejects_unsafe_members(inputs, unsafe):
    data = io.BytesIO()
    with tarfile.open(fileobj=data, mode="w", format=tarfile.PAX_FORMAT if unsafe=="pax" else tarfile.USTAR_FORMAT) as archive:
        member = tarfile.TarInfo({"traversal":"../escape","absolute":"/etc/passwd"}.get(unsafe,"safe"))
        member.mode,member.uid,member.gid,member.size = 0o600,998,998,4
        if unsafe in {"symlink","hardlink","device"}:
            member.type = {"symlink":tarfile.SYMTYPE,"hardlink":tarfile.LNKTYPE,"device":tarfile.CHRTYPE}[unsafe]
            member.linkname,member.size = "/etc/passwd",0
        if unsafe == "pax":
            member.pax_headers = {"path":"safe"}
        archive.addfile(member, io.BytesIO(b"data") if member.isfile() else None)
        if unsafe in {"duplicate","file_ancestor"}:
            additional = tarfile.TarInfo("safe" if unsafe=="duplicate" else "safe/child")
            additional.size = 4
            archive.addfile(additional, io.BytesIO(b"data"))
    path = inputs["state"]/"unsafe.tar"
    path.write_bytes(data.getvalue())
    path.chmod(0o600)
    descriptor = {"path":str(path),"bytes":path.stat().st_size,"sha256":hashlib.sha256(path.read_bytes()).hexdigest()}
    with pytest.raises(mod.RestoreFailure,match="component_archive"):
        mod._component_archive(descriptor,maximum_bytes=3 if unsafe=="oversize" else 1024)


def test_component_sql_failure_retains_safe_actual_client_facts_without_stderr_or_stdout(components):
    docker=ComponentDocker(components)
    def failed(command,**kwargs):
        if "psql" in command and kwargs.get("input") and b"pg_catalog.pg_authid" in kwargs["input"]:
            return subprocess.CompletedProcess(command,3,stdout="synthetic-private-password-verifier",stderr='psql:<stdin>:2: ERROR:  42703: column "rolconfig" does not exist\n')
        return docker(command,**kwargs)
    code,record=run_components(components,failed)
    facts=record["component_failure"]
    assert code==2 and facts["stage"]=="globals" and facts["operation"]=="executor_before_globals"
    assert facts["returncode"]==3 and facts["sqlstate"]=="42703" and facts["input_bytes"]>0
    assert record["cleanup"]=="passed"
    assert all(value not in json.dumps(record) for value in ("synthetic-private-password-verifier","rolconfig","synthetic_stderr"))


@pytest.mark.parametrize("failure", ["mounted","extra_tree","directory"])
def test_untracked_file_or_mount_failures_cannot_inherit_a_successful_sql_failure(components,failure):
    code,record=run_components(components,ComponentDocker(components,failure))
    assert code==2 and record["cleanup"]=="passed" and "component_failure" not in record


@pytest.fixture
def helper_kernel(inputs, monkeypatch):
    """Simulate cgroup files only; lifecycle tests use actual owned fork/EOF.

    This does not qualify native cgroup/AS enforcement. No /sys control is written.
    """
    kernel = inputs["state"] / "kernel"
    kernel.mkdir()
    original = kernel / "original"
    original.mkdir()
    (original / "cgroup.procs").touch()
    members = kernel / "members"
    members.mkdir()
    pytest_pid = os.getpid()
    original_lstat = os.lstat

    def lstat(*args, **kwargs):
        info = original_lstat(*args, **kwargs)
        return SimpleNamespace(**{name: (0 if name == "st_uid" else getattr(info, name))
                                  for name in dir(info) if name.startswith("st_")})

    controls = ("cpu.max", "memory.max", "memory.swap.max", "pids.max", "memory.oom.group",
                "cgroup.subtree_control", "cgroup.procs", "cgroup.kill", "cgroup.events")

    def make(path):
        path.mkdir()
        for name in controls:
            (path / name).touch()

    def join(fd):
        group = Path(os.readlink(f"/proc/self/fd/{fd}")).parent
        (members / str(os.getpid())).write_text(str(group))

    def alive(pid):
        try:
            return Path(f"/proc/{pid}/stat").read_text().rsplit(") ", 1)[1][0] != "Z"
        except FileNotFoundError:
            return False

    def empty(path):
        return not any(Path(item.read_text()).is_relative_to(path) and alive(int(item.name))
                       for item in members.iterdir())

    def kill(fd):
        path = Path(os.readlink(f"/proc/self/fd/{fd}")).parent
        assert path.name in {"worker", "watchdog"}
        for item in members.iterdir():
            pid = int(item.name)
            if Path(item.read_text()).is_relative_to(path) and alive(pid):
                assert pid != pytest_pid, "test must never kill pytest or another caller"
                os.kill(pid, signal.SIGKILL)

    def remove(path):
        for name in controls:
            (path / name).unlink()
        path.rmdir()

    monkeypatch.setattr(os, "lstat", lstat)
    monkeypatch.setattr(mod, "_helper_address_limit", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(mod, "_helper_cgroup_root", lambda: (kernel, original))
    monkeypatch.setattr(mod, "_helper_make_group", make)
    monkeypatch.setattr(mod, "_helper_join", join)
    monkeypatch.setattr(mod, "_helper_current_group", lambda _root: Path((members / str(os.getpid())).read_text()))
    monkeypatch.setattr(mod, "_helper_empty", empty)
    monkeypatch.setattr(mod, "_helper_kill", kill)
    monkeypatch.setattr(mod, "_helper_remove_group", remove)
    return dict(kernel=kernel, original=original, members=members)


def test_helper_envelope_normal_completion_bounds_combined_controls_and_releases_groups(inputs, helper_kernel):
    envelope = mod._DiagnosticHelperEnvelope(inputs["budget_path"], inputs["budget_sha"]).start()
    assert mod._helper_read(envelope.root / "cpu.max") == "100000 100000"
    assert mod._helper_read(envelope.root / "memory.max") == str(384 * MIB)
    assert mod._helper_read(envelope.root / "memory.swap.max") == "0"
    assert mod._helper_read(envelope.root / "pids.max") == "64"
    assert mod._helper_read(envelope.root / "worker/memory.max") == str(320 * MIB)
    assert mod._helper_read(envelope.root / "watchdog/memory.max") == str(64 * MIB)
    record = envelope.close()
    assert record["status"] == "passed" and record["helper_groups_absent"] is True
    assert not envelope.root.exists() and inputs["dump"].exists()


def test_helper_never_adopts_or_changes_an_existing_group(inputs, helper_kernel):
    group = helper_kernel["kernel"] / ("costflow-recovery-" + inputs["budget_sha"])
    group.mkdir()
    sentinel = group / "unrelated"
    sentinel.write_text("keep")
    with pytest.raises(FileExistsError):
        mod._DiagnosticHelperEnvelope(inputs["budget_path"], inputs["budget_sha"]).start()
    assert sentinel.read_text() == "keep" and inputs["dump"].exists()


@pytest.mark.parametrize("reason,expected", [
    ("private_mount", "helper_initial_cgroup_unverified"),
    ("hidden_ancestor", "helper_hidden_cgroup_ancestors"),
    ("controllers", "helper_controllers_not_delegated"),
    ("traversal", "helper_cgroup_membership_rejected"),
    ("extra_membership", "helper_cgroup_membership_rejected")])
def test_helper_cgroup_prerequisite_rejection_is_read_only(tmp_path, monkeypatch, reason, expected):
    root = tmp_path / "cgroup"
    root.mkdir()
    mounts, membership = tmp_path / "mountinfo", tmp_path / "membership"
    mounts.write_text(f"1 0 0:1 / {root} rw - cgroup2 cgroup rw\n")
    membership.write_text("0::/scope\n")
    (root / "cgroup.subtree_control").write_text("cpu memory pids")
    if reason == "private_mount":
        mounts.write_text(f"1 0 0:1 /.. {root} rw - cgroup2 cgroup rw\n")
    elif reason == "hidden_ancestor":
        (root / "memory.max").write_text("max")
    elif reason == "controllers":
        (root / "cgroup.subtree_control").write_text("cpu")
    elif reason == "traversal":
        membership.write_text("0::/../outside\n")
    elif reason == "extra_membership":
        membership.write_text("0::/scope\n1:cpu:/scope\n")
    paths = {"/sys/fs/cgroup": root, "/proc/self/mountinfo": mounts, "/proc/self/cgroup": membership}
    monkeypatch.setattr(mod, "Path", lambda item: paths.get(str(item), Path(item)))
    original_open = open
    monkeypatch.setattr(mod, "open", lambda item, *a, **kw: original_open(paths.get(str(item), item), *a, **kw), raising=False)
    original = {str(item): item.read_bytes() for item in tmp_path.rglob("*") if item.is_file()}
    with pytest.raises(mod.RestoreFailure, match=expected):
        mod._helper_cgroup_root()
    assert {str(item): item.read_bytes() for item in tmp_path.rglob("*") if item.is_file()} == original


def test_helper_lost_watchdog_blocks_work_and_only_releases_empty_owned_groups(inputs, helper_kernel):
    envelope = mod._DiagnosticHelperEnvelope(inputs["budget_path"], inputs["budget_sha"]).start()
    os.kill(envelope.pid, signal.SIGKILL)
    deadline = time.monotonic() + 2
    while time.monotonic() < deadline:
        try:
            envelope.verify()
        except mod.RestoreFailure as error:
            assert error.error_code == "helper_watchdog_lost"
            break
        time.sleep(0.02)
    else:
        pytest.fail("watchdog death must stop subsequent work")
    with pytest.raises(mod.RestoreFailure, match="helper_watchdog_lost"):
        envelope.close()
    assert not envelope.root.exists() and inputs["dump"].exists()


def test_supervised_restore_requires_complete_helper_reserve_before_any_kernel_mutation(inputs, monkeypatch):
    def forbidden(*_args, **_kwargs):
        pytest.fail("incomplete budget must not create a cgroup or Docker target")
    monkeypatch.setattr(mod._DiagnosticHelperEnvelope, "start", forbidden)
    output = inputs["state"] / "supervised-reserve.json"
    sink = io.StringIO()
    code = mod.main(["--same-host-diagnostic", "--dump", str(inputs["dump"]),
        "--budget-json", str(inputs["budget_path"]), "--expected-budget-sha256", inputs["budget_sha"],
        "--precheck-json", str(inputs["precheck_path"]), "--json-out", str(output), "--apply", "--supervised"],
        runner=forbidden, stdout=sink)
    assert code == 2 and json.loads(sink.getvalue())["error_code"] == "helper_complete_reserve_required"


def supervised_policy(inputs):
    budget, precheck = copy.deepcopy(inputs["budget"]), copy.deepcopy(inputs["precheck"])
    budget.update(image=mod.SUPABASE_DIAGNOSTIC_IMAGE, helper_memory_reserve_bytes=704*MIB, production_memory_reserve_bytes=1088*MIB,
                  production_root_reserve_bytes=8*1024**3, swap_free_floor_bytes=32*MIB, pgdata_tmpfs_mib=192)
    precheck["root"]["available_bytes"] = 14*1024**3
    precheck["memory_bytes"]["SwapFree"] = 64*MIB
    return budget, precheck


@pytest.mark.parametrize("pg,tmpfs,required", [(512,192,2304), (768,384,2560), (1024,512,2816)])
def test_supervised_memory_policy_counts_pages_charged_before_migration(inputs, pg, tmpfs, required):
    budget, precheck = supervised_policy(inputs)
    budget.update(memory_mib=pg, pgdata_tmpfs_mib=tmpfs)
    precheck["memory_bytes"]["MemAvailable"] = required*MIB
    admitted = mod._diagnostic_budget(budget, precheck, now=datetime.now(UTC))
    policy = mod._supervised_budget(budget, precheck)
    assert admitted["memory_required_bytes"] == required*MIB
    assert policy["reserved_helper_bytes"] == 704*MIB
    assert policy["cgroup_memory_bytes"] + policy["pre_entry_address_space_bytes"] == 704*MIB
    assert policy["native_enforcement_qualified"] is False
    precheck["memory_bytes"]["MemAvailable"] -= 1
    with pytest.raises(mod.RestoreFailure, match="diagnostic_headroom_insufficient"):
        mod._diagnostic_budget(budget, precheck, now=datetime.now(UTC))


@pytest.mark.parametrize("change,expected", [
    ({"helper_memory_reserve_bytes":384*MIB}, "helper_complete_reserve_required"),
    ({"production_memory_reserve_bytes":1088*MIB-1}, "helper_fixed_resource_policy_required"),
    ({"production_root_reserve_bytes":8*1024**3-1}, "helper_fixed_resource_policy_required"),
    ({"swap_free_floor_bytes":32*MIB-1}, "helper_fixed_resource_policy_required"),
    ({"image":IMAGE}, "helper_fixed_resource_policy_required"),
    ({"pgdata_tmpfs_mib":128}, "helper_fixed_resource_policy_required"),
    ({"additional_root_peak_bytes":4*1024**3+256*MIB+1}, "helper_fixed_resource_policy_required")])
def test_supervised_policy_cannot_silently_lower_reserves_or_expand_caps(inputs, change, expected):
    budget, precheck = supervised_policy(inputs)
    budget.update(change)
    with pytest.raises(mod.RestoreFailure, match=expected):
        mod._supervised_budget(budget, precheck)


def test_supervised_full_scratch_headroom_is_not_replaced_by_small_dump_arithmetic(inputs):
    budget, precheck = supervised_policy(inputs)
    threshold = 8*1024**3 + 4*1024**3 + 256*MIB
    precheck["root"]["available_bytes"] = threshold
    assert mod._supervised_budget(budget, precheck)["minimum_root_available_bytes"] == threshold
    precheck["root"]["available_bytes"] -= 1
    with pytest.raises(mod.RestoreFailure, match="helper_complete_root_headroom_required"):
        mod._supervised_budget(budget, precheck)


def test_helper_address_limit_rejects_preexisting_usage_before_relying_on_migration_budget(monkeypatch):
    calls = []
    monkeypatch.setattr(resource, "getrlimit", lambda _kind: (resource.RLIM_INFINITY, resource.RLIM_INFINITY))
    monkeypatch.setattr(resource, "setrlimit", lambda *args: calls.append(args))
    monkeypatch.setattr(mod, "_helper_read", lambda _path: "81921 1 0 0 0 0 0")
    monkeypatch.setattr(os, "sysconf", lambda _name: 4096)
    with pytest.raises(mod.RestoreFailure, match="helper_existing_address_space_over_cap"):
        mod._helper_address_limit(320*MIB)
    assert calls == []
    monkeypatch.setattr(mod, "_helper_read", lambda _path: "81920 1 0 0 0 0 0")
    mod._helper_address_limit(320*MIB)
    assert calls == [(resource.RLIMIT_AS, (320*MIB,320*MIB)), (resource.RLIMIT_CORE,(0,0))]


def test_supervised_entry_retains_restore_contract_and_independent_terminal_cleanup(inputs, helper_kernel, monkeypatch):
    # This is a fake image/client/kernel contract, not a native restore.
    monkeypatch.setattr(mod, "SUPABASE_DIAGNOSTIC_IMAGE", IMAGE)
    monkeypatch.setattr(mod, "_diagnostic_image_defaults", lambda _image: {})
    monkeypatch.setattr(mod, "_diagnostic_defaults_paths", lambda _image: {})
    budget, precheck = supervised_policy(inputs)
    inputs["precheck_sha"] = private_json(inputs["precheck_path"], precheck)
    budget["precheck_sha256"] = inputs["precheck_sha"]
    inputs["budget_sha"] = private_json(inputs["budget_path"], budget)
    inputs["budget"] = budget
    monkeypatch.setattr(mod, "_diagnostic_capacity", lambda:(3*1024**3,14*1024**3,64*MIB))
    docker = Docker(inputs)
    def restored(command, **kwargs):
        if "inspect" in command and mod.IDENTITY_FORMAT in command and not docker.created:
            return subprocess.CompletedProcess(command, 1, stdout="", stderr="")
        result = docker(command, **kwargs)
        if "inspect" in command and "{{json .}}" in command:
            result.stdout = result.stdout.replace("size=128m", "size=192m")
        if "rm" in command:
            docker.created = False
        return result
    sink = io.StringIO()
    code = mod.main(["--same-host-diagnostic", "--dump", str(inputs["dump"]),
        "--budget-json", str(inputs["budget_path"]), "--expected-budget-sha256", inputs["budget_sha"],
        "--precheck-json", str(inputs["precheck_path"]), "--json-out", str(inputs["state"] / "supervised.json"),
        "--apply", "--supervised"], runner=restored, run_id_factory=lambda:RUN_ID,
        secret_factory=lambda:"synthetic-secret", sleeper=lambda _:None, environ={}, stdout=sink)
    record = json.loads(sink.getvalue())
    assert code == 0 and record["status"] == "database_diagnostic_passed"
    assert record["helper_supervision"]["status"] == "passed" and record["helper_policy"]["reserved_helper_bytes"] == 704*MIB
    assert record["complete_recovery_qualified"] is False and inputs["dump"].exists()
    assert not (helper_kernel["kernel"] / ("costflow-recovery-" + inputs["budget_sha"])).exists()


def test_supervised_start_fork_failure_releases_only_new_groups_and_every_owned_fd(inputs, helper_kernel, monkeypatch):
    baseline = len(list(Path("/proc/self/fd").iterdir()))
    def failed_fork():
        raise OSError(11, "synthetic fork denied")
    monkeypatch.setattr(os, "fork", failed_fork)
    envelope = mod._DiagnosticHelperEnvelope(inputs["budget_path"], inputs["budget_sha"])
    with pytest.raises(OSError, match="synthetic fork denied"):
        envelope.start()
    assert not envelope.root.exists()
    assert len(list(Path("/proc/self/fd").iterdir())) == baseline
    assert inputs["dump"].exists() and helper_kernel["original"].exists()


def test_supervised_start_readiness_failure_reaps_its_exact_child_and_releases_owned_groups(inputs, helper_kernel, monkeypatch):
    original_current = mod._helper_current_group
    owner = os.getpid()
    def wrong_child(root):
        return helper_kernel["original"] if os.getpid() != owner else original_current(root)
    monkeypatch.setattr(mod, "_helper_current_group", wrong_child)
    baseline = len(list(Path("/proc/self/fd").iterdir()))
    envelope = mod._DiagnosticHelperEnvelope(inputs["budget_path"], inputs["budget_sha"])
    with pytest.raises(mod.RestoreFailure, match="helper_watchdog_not_ready"):
        envelope.start()
    assert envelope.reaped and not envelope.root.exists() and inputs["dump"].exists()
    assert len(list(Path("/proc/self/fd").iterdir())) == baseline


def test_supervised_normal_completion_independently_checks_positive_container_absence(inputs, helper_kernel):
    reservation = dict(schema="costflow.same_host_diagnostic_attempt.v1", budget_sha256=inputs["budget_sha"],
                       run_id=RUN_ID, state="reserved_before_container_creation", decoded_basename=inputs["dump"].name)
    attempt = inputs["state"] / ("attempt-" + inputs["budget_sha"] + ".json")
    attempt.write_text(json.dumps(reservation) + "\n" + json.dumps({"state":"terminal",
                       "status":"database_diagnostic_passed", "cleanup":"passed"}) + "\n")
    attempt.chmod(0o600)
    (inputs["state"] / "same-host-restore.lock").touch(mode=0o600)
    def unreadable(command, **_kwargs):
        return subprocess.CompletedProcess(command, 1, stdout="", stderr="private-not-exported")
    envelope = mod._DiagnosticHelperEnvelope(inputs["budget_path"], inputs["budget_sha"], runner=unreadable).start()
    with pytest.raises(mod.RestoreFailure, match="helper_cleanup_unverified"):
        envelope.close()
    receipt = json.loads((inputs["state"] / ("helper-terminal-" + inputs["budget_sha"] + ".json")).read_text())
    assert receipt["status"] == "blocked" and receipt["helper_groups_absent"] is True
    assert not envelope.root.exists() and inputs["dump"].exists()


def test_supervised_cleanup_requires_positive_absence_and_retains_source(inputs):
    attempt = inputs["state"] / ("attempt-" + inputs["budget_sha"] + ".json")
    reservation = dict(schema="costflow.same_host_diagnostic_attempt.v1", budget_sha256=inputs["budget_sha"],
                       run_id=RUN_ID, state="reserved_before_container_creation", decoded_basename=inputs["dump"].name)
    attempt.write_text(json.dumps(reservation) + "\n" + json.dumps({"state": "terminal",
                       "status": "database_diagnostic_passed", "cleanup": "passed"}) + "\n")
    attempt.chmod(0o600)
    (inputs["state"] / "same-host-restore.lock").touch(mode=0o600)
    calls = []

    def absent(command, **_kwargs):
        calls.append(command)
        return subprocess.CompletedProcess(command, 1 if "inspect" in command else 0, stdout="", stderr="")

    sink = io.StringIO()
    code = mod.main(["--same-host-cleanup", "--budget-json", str(inputs["budget_path"]),
        "--expected-budget-sha256", inputs["budget_sha"], "--json-out", str(inputs["state"] / "absent-cleanup.json"),
        "--supervised-terminal"], runner=absent, stdout=sink)
    assert code == 0 and json.loads(sink.getvalue())["container_cleanup"] == "verified_owned_name_absent"
    assert len([call for call in calls if "ps" in call]) == 2
    assert not any("rm" in call for call in calls) and inputs["dump"].exists()


def test_supervised_verified_terminal_allows_later_exact_decoded_cleanup_without_receipt_growth(inputs):
    attempt = inputs["state"] / ("attempt-" + inputs["budget_sha"] + ".json")
    reservation = dict(schema="costflow.same_host_diagnostic_attempt.v1", budget_sha256=inputs["budget_sha"],
                       run_id=RUN_ID, state="reserved_before_container_creation", decoded_basename=inputs["dump"].name)
    attempt.write_text(json.dumps(reservation) + "\n" + json.dumps({"state":"terminal",
                       "status":"database_diagnostic_passed", "cleanup":"passed"}) + "\n" +
                       json.dumps({"state":"cleanup_terminal", "status":"owned_cleanup_passed"}) + "\n")
    attempt.chmod(0o600)
    before = attempt.read_bytes()
    (inputs["state"] / "same-host-restore.lock").touch(mode=0o600)
    def absent(command, **_kwargs):
        return subprocess.CompletedProcess(command, 1 if "inspect" in command else 0, stdout="", stderr="")
    sink = io.StringIO()
    code = mod.main(["--same-host-cleanup", "--budget-json", str(inputs["budget_path"]),
        "--expected-budget-sha256", inputs["budget_sha"], "--json-out", str(inputs["state"] / "decoded-cleanup.json"),
        "--supervised-terminal", "--remove-owned-decoded"], runner=absent, stdout=sink)
    assert code == 0 and json.loads(sink.getvalue())["decoded_cleanup"] == "verified_owned_decoded_removed"
    assert attempt.read_bytes() == before and not inputs["dump"].exists()


@pytest.mark.parametrize("failure", ["foreign_identity", "presence", "unreadable_presence", "failed_terminal"])
def test_supervised_cleanup_cannot_turn_uncertain_or_failed_identity_into_deletion(inputs, failure):
    reservation = dict(schema="costflow.same_host_diagnostic_attempt.v1", budget_sha256=inputs["budget_sha"],
                       run_id=RUN_ID, state="reserved_before_container_creation", decoded_basename=inputs["dump"].name)
    terminal = {"state": "terminal", "status": "blocked", "cleanup": "failed" if failure == "failed_terminal" else "passed"}
    path = inputs["state"] / ("attempt-" + inputs["budget_sha"] + ".json")
    path.write_text(json.dumps(reservation) + "\n" + json.dumps(terminal) + "\n")
    path.chmod(0o600)
    (inputs["state"] / "same-host-restore.lock").touch(mode=0o600)
    calls = []

    def unknown(command, **_kwargs):
        calls.append(command)
        if "inspect" in command:
            return subprocess.CompletedProcess(command, 0 if failure == "foreign_identity" else 1,
                stdout=CID + "|/foreign|" + IMAGE_ID + "|" + RUN_ID + "|" + inputs["budget"]["decoded_dump_sha256"], stderr="")
        return subprocess.CompletedProcess(command, 1 if failure == "unreadable_presence" else 0,
                                           stdout=CID if failure == "presence" else "", stderr="")

    sink = io.StringIO()
    code = mod.main(["--same-host-cleanup", "--budget-json", str(inputs["budget_path"]),
        "--expected-budget-sha256", inputs["budget_sha"], "--json-out", str(inputs["state"] / "blocked-cleanup.json"),
        "--supervised-terminal", "--remove-owned-decoded"], runner=unknown, stdout=sink)
    assert code == 2 and json.loads(sink.getvalue())["status"] == "blocked"
    assert not any("rm" in call for call in calls) and inputs["dump"].exists()
    if failure == "failed_terminal":
        assert not calls


@pytest.mark.parametrize("loss", ["sigkill", "deadline", "limit_drift"])
def test_controller_loss_watchdog_reuses_owned_cleanup_and_reaps_every_synthetic_process(inputs, helper_kernel, monkeypatch, loss):
    # Become a temporary subreaper for this test's own grandchild only.
    libc = ctypes.CDLL(None)
    previous = ctypes.c_int()
    assert libc.prctl(37, ctypes.byref(previous), 0, 0, 0) == 0
    assert libc.prctl(36, 1, 0, 0, 0) == 0
    target = inputs["state"] / "synthetic-owned-container"
    target.write_text("owned")
    attempt = inputs["state"] / ("attempt-" + inputs["budget_sha"] + ".json")
    attempt.write_text(json.dumps(dict(schema="costflow.same_host_diagnostic_attempt.v1",
        budget_sha256=inputs["budget_sha"], run_id=RUN_ID, state="reserved_before_container_creation",
        decoded_basename=inputs["dump"].name)) + "\n")
    attempt.chmod(0o600)
    (inputs["state"] / "same-host-restore.lock").touch(mode=0o600)
    ready = inputs["state"] / "controller-ready"

    def docker(command, **_kwargs):
        if "inspect" in command:
            value = "|".join([CID, "/" + mod.CONTAINER_PREFIX + RUN_ID, IMAGE_ID, RUN_ID,
                              inputs["budget"]["decoded_dump_sha256"]])
            return subprocess.CompletedProcess(command, 0 if target.exists() else 1, stdout=value, stderr="")
        if "rm" in command:
            assert command[-1] == CID
            target.unlink()
        return subprocess.CompletedProcess(command, 0, stdout=CID if "ps" in command and target.exists() else "", stderr="")

    if loss == "deadline":
        monkeypatch.setattr(mod, "HELPER_WORK_SECONDS", 0.2)
    controller = os.fork()
    if controller == 0:
        try:
            envelope = mod._DiagnosticHelperEnvelope(inputs["budget_path"], inputs["budget_sha"], runner=docker).start()
            if loss == "limit_drift":
                (envelope.root / "cpu.max").write_text("max 100000")
            ready.write_text(str(envelope.pid))
            while True:
                time.sleep(0.05)
        finally:
            os._exit(2)
    watchdog = None
    try:
        deadline = time.monotonic() + 8
        while not ready.exists() and time.monotonic() < deadline:
            time.sleep(0.02)
        assert ready.exists()
        watchdog = int(ready.read_text())
        if loss == "sigkill":
            os.kill(controller, signal.SIGKILL)
        assert os.waitpid(controller, 0)[1] == signal.SIGKILL
        assert os.waitpid(watchdog, 0)[1] == 0
        result = json.loads((inputs["state"] / ("helper-terminal-" + inputs["budget_sha"] + ".json")).read_text())
        expected = {"sigkill": "controller_loss", "deadline": "helper_work_deadline",
                    "limit_drift": "helper_control_changed"}[loss]
        assert result["status"] == "passed" and result["reason"] == expected
        assert result["helper_groups_absent"] is True and not target.exists()
        assert inputs["dump"].exists(), "source is retained unless explicit owned-file cleanup is selected"
        assert not (helper_kernel["kernel"] / ("costflow-recovery-" + inputs["budget_sha"])).exists()
    finally:
        for pid in (controller, watchdog):
            if pid:
                try:
                    os.kill(pid, signal.SIGKILL)
                    os.waitpid(pid, 0)
                except (ChildProcessError, ProcessLookupError):
                    pass
        assert libc.prctl(36, previous.value, 0, 0, 0) == 0


@pytest.fixture
def batch_inputs(components, monkeypatch):
    """Real local zstd; injected host/image/cgroup/client, never production data."""
    from scripts import ops_backup_daily_diagnostics as daily
    from scripts import ops_same_host_restore_preflight as preflight
    from scripts.staging_restore_binding import recovery_capture_sha256

    inputs = components["inputs"]
    state = inputs["state"]
    monkeypatch.setattr(mod.os, "getuid", lambda: 0)
    monkeypatch.setattr(mod.sys, "dont_write_bytecode", True)
    monkeypatch.setattr(mod, "SUPABASE_DIAGNOSTIC_IMAGE", IMAGE)
    monkeypatch.setattr(mod, "_diagnostic_image_defaults", lambda _image: {})
    monkeypatch.setattr(mod, "_diagnostic_defaults_paths", lambda _image: {})
    monkeypatch.setattr(mod, "_diagnostic_capacity", lambda: (3*1024**3, 14*1024**3, 64*MIB))
    daily_dir = Path(tempfile.mkdtemp(prefix="costflow-batch-fixture-", dir=mod.ROOT.parent))
    source_name = daily.allowed_names(datetime.now(UTC))[0]
    source = daily_dir / source_name
    payload = inputs["dump"].read_bytes()
    compressed = subprocess.run(["/usr/bin/zstd", "--compress", "--stdout", "--quiet"], input=payload,
                                capture_output=True, check=True, timeout=5).stdout
    source.write_bytes(compressed)
    source.chmod(0o644)
    monkeypatch.setattr(daily, "COMPONENTS", tuple(daily_dir.parts[1:]))
    original_open = os.open
    def open_file(name, flags, *args, **kwargs):
        if name in ("zstd", "/usr/bin/zstd"):
            flags &= ~os.O_NOATIME
        return original_open(name, flags, *args, **kwargs)
    monkeypatch.setattr(os, "open", open_file)
    host = {"schema": "costflow.same_host_restore_resource_observation.v1", "status": "resource_observation",
            "root": {"available_bytes": 14*1024**3}, "memory_bytes": {"MemAvailable": 3*1024**3, "SwapFree": 64*MIB}}
    monkeypatch.setattr(preflight, "observe", lambda: copy.deepcopy(host))
    restore = {key: value for key, value in inputs["budget"].items() if key != "precheck_sha256"}
    restore.update(source_dump_sha256=hashlib.sha256(compressed).hexdigest(), memory_mib=512, pgdata_tmpfs_mib=192,
        helper_memory_reserve_bytes=704*MIB, production_memory_reserve_bytes=1088*MIB,
        production_root_reserve_bytes=8*1024**3, additional_root_peak_bytes=4*1024**3+256*MIB,
        swap_free_floor_bytes=32*MIB, timeout_seconds=300)
    decode = {key: restore[key] for key in ("instance_id", "accepted_decision_reference", "source_dump_sha256",
        "helper_memory_reserve_bytes", "production_memory_reserve_bytes", "production_root_reserve_bytes",
        "additional_root_peak_bytes", "swap_free_floor_bytes")}
    decode.update(schema="costflow.same_host_decode_budget.v1", source_dump_name=source_name, source_bytes=len(compressed),
        decoder_sha256=hashlib.sha256(Path("/usr/bin/zstd").read_bytes()).hexdigest(),
        maximum_decoded_bytes=4*1024**3, timeout_seconds=180)
    plan = components["plan"]
    capture_sha = recovery_capture_sha256(components["coverage"]["capture"])
    def triple(value):
        return {"sql_sha256": value["sql"]["sha256"], "expected_stdout_sha256": value["expected_stdout_sha256"],
                "source_sha256": value["source_sha256"]}
    projection = {"origin": "source", "independently_captured": True,
        "source_fingerprint_sha256": plan["source_fingerprint_sha256"], "capture_sha256": capture_sha,
        "globals": {**triple(plan["globals"]["oracle"]), "source_globals_sha256": plan["globals"]["raw"]["sha256"]},
        "databases": {name: {**triple(value["oracle"]), "dump_sha256": value["dump"]["sha256"]}
                      for name, value in plan["databases"].items()}}
    projection_path = state / "source-projection.json"
    private_json(projection_path, projection)
    def descriptor(path):
        return {"path": str(path), "sha256": hashlib.sha256(path.read_bytes()).hexdigest(), "bytes": path.stat().st_size}
    packet = {"schema": "costflow.same_host_recovery_batch.v1", "instance_id": "lhins-aj1j9uqu",
        "accepted_decision_reference": restore["accepted_decision_reference"], "decode_budget": decode, "restore_budget": restore,
        "components": descriptor(components["path"]), "oracle_projection": descriptor(projection_path),
        "capture_artifacts": {**plan["archives"], "globals": plan["globals"]["raw"],
                              "image_inventory": descriptor(state / "images.json"),
                              "business_oracle": descriptor(state / "business-oracle.json")},
        "expected_capture_sha256": capture_sha, "expected_database_names": sorted(plan["databases"]),
        "docker_metadata_peak_bytes": MIB, "docker_metadata_qualification_reference": "synthetic-declared-not-measured"}
    packet_path = state / "batch-input.json"
    def save():
        packet_path.write_bytes(mod._batch_bytes(packet))
        packet_path.chmod(0o600)
        return hashlib.sha256(packet_path.read_bytes()).hexdigest()
    yield {**components, "packet": packet, "packet_path": packet_path, "packet_sha": save(), "save": save,
           "source": source, "source_bytes": compressed, "projection": projection, "projection_path": projection_path}
    source.unlink()
    daily_dir.rmdir()


class BatchDocker(ComponentDocker):
    def __call__(self, command, **kwargs):
        state = mod.DIAGNOSTIC_STATE
        if (state / "restore-budget.json").exists():
            self.inputs["budget"] = mod._diagnostic_record(state / "restore-budget.json")
            self.components["path"] = state / "components.json"
            self.components["sha"] = self.inputs["budget"]["components_plan_sha256"]
            self.components["plan"] = mod._component_record(self.components["path"], self.components["sha"])
            self.inputs["dump"] = Path(self.components["plan"]["databases"]["postgres"]["dump"]["path"])
        if "inspect" in command and mod.IDENTITY_FORMAT in command and not self.created:
            return subprocess.CompletedProcess(command, 1, stdout="", stderr="")
        result = super().__call__(command, **kwargs)
        if "inspect" in command and "{{json .}}" in command:
            result.stdout = result.stdout.replace("size=128m", "size=192m").replace('"60s"', '"300s"')
        if "rm" in command:
            self.created = False
        return result


def run_batch(data, *, apply=True, runner=None):
    sink = io.StringIO()
    args = ["--same-host-batch", "--batch-json", str(data["packet_path"]), "--expected-batch-sha256", data["packet_sha"]]
    if apply:
        args.append("--apply")
    code = mod.main(args, runner=runner, run_id_factory=lambda: RUN_ID, secret_factory=lambda: "fixture-secret",
                    sleeper=lambda _: None, environ={}, stdout=sink)
    return code, json.loads(sink.getvalue())


def test_batch_real_local_decode_retained_component_oracles_and_independent_cleanup(batch_inputs, helper_kernel):
    original = batch_inputs["inputs"]["dump"]
    docker = BatchDocker(batch_inputs)
    code, record = run_batch(batch_inputs, runner=docker)
    assert code == 0 and record["status"] == "components_restored_and_oracles_matched", record
    assert record["cleanup"]["status"] == "passed" and record["cleanup"]["helper_groups_absent"] is True
    assert record["cleanup"]["decoded_cleanup"] == "verified_owned_decoded_removed"
    assert not batch_inputs["inputs"]["dump"].exists() and original.exists()
    assert batch_inputs["source"].read_bytes() == batch_inputs["source_bytes"]
    assert record["policy"]["total_seconds"] == 900 and record["complete_recovery_qualified"] is False
    assert record["oracle_contract"]["source_oracle_contract_validated"] is True
    assert record["oracle_contract"]["capture_authenticity_verified"] is False
    assert "synthetic-private-content" not in json.dumps(record)
    assert not docker.created and docker.oracle_counts == {"globals": 2, "postgres": 2, "supabase": 2}
    assert run_batch(batch_inputs, runner=docker)[0] == 2, "exclusive operation is never adopted/replayed"


def test_batch_inherited_origin_keeps_prepare_restore_and_cleanup_in_one_budget(batch_inputs, helper_kernel, monkeypatch):
    origin = mod.time.monotonic() - 200
    observed = []
    initialize = mod._DiagnosticHelperEnvelope.__init__
    def track(self, *args, **kwargs):
        observed.append(kwargs["work_deadline"])
        initialize(self, *args, **kwargs)
    monkeypatch.setattr(mod._DiagnosticHelperEnvelope, "__init__", track)
    sink = io.StringIO()
    code = mod._batch_main(["--batch-json", str(batch_inputs["packet_path"]), "--expected-batch-sha256",
        batch_inputs["packet_sha"], "--apply"], runner=BatchDocker(batch_inputs), run_id_factory=lambda: RUN_ID,
        secret_factory=lambda: "fixture-secret", sleeper=lambda _: None, environ={}, stdout=sink, operation_started=origin)
    record = json.loads(sink.getvalue())
    assert code == 0 and record["cleanup"]["status"] == "passed", record
    assert observed == [origin + 810]
    assert record["policy"]["total_seconds"] == 900 and record["policy"]["cleanup_seconds"] == 90


@pytest.mark.parametrize("change", ["oracle", "capture", "databases", "files", "tmpfs", "extra_plan"])
def test_batch_bad_source_bindings_block_before_decode_or_target(batch_inputs, helper_kernel, monkeypatch, change):
    packet, plan = batch_inputs["packet"], batch_inputs["plan"]
    if change == "oracle":
        batch_inputs["projection"]["databases"]["_supabase"]["expected_stdout_sha256"] = "0"*64
        private_json(batch_inputs["projection_path"], batch_inputs["projection"])
        packet["oracle_projection"].update(sha256=hashlib.sha256(batch_inputs["projection_path"].read_bytes()).hexdigest(),
                                          bytes=batch_inputs["projection_path"].stat().st_size)
    elif change == "capture":
        packet["expected_capture_sha256"] = "0"*64
    elif change == "databases":
        packet["expected_database_names"].append("missing_extra")
    elif change == "files":
        packet["capture_artifacts"]["files"]["sha256"] = "0"*64
    else:
        plan.update({"file_tmpfs_mib": 17} if change == "tmpfs" else {"unexpected": True})
        sha = private_json(batch_inputs["path"], plan)
        packet["components"].update(sha256=sha, bytes=batch_inputs["path"].stat().st_size)
        packet["restore_budget"]["components_plan_sha256"] = sha
    batch_inputs["packet_sha"] = batch_inputs["save"]()
    monkeypatch.setattr(mod, "_bounded_decode", lambda *a, **kw: pytest.fail("invalid source starts decoder"))
    docker = BatchDocker(batch_inputs)
    code, record = run_batch(batch_inputs, runner=docker)
    assert code == 2 and record["phase"] == "source_oracles" and record["cleanup"]["status"] == "passed", record
    assert not docker.calls
    assert batch_inputs["source"].read_bytes() == batch_inputs["source_bytes"]


@pytest.mark.parametrize("change", ["missing", "boolean_memory", "bad_image_id", "missing_startup", "bad_source_name",
                                  "empty_projection", "extra_artifact", "oversize_metadata", "missing_postgres"])
def test_batch_closed_definition_rejects_before_kernel_io(batch_inputs, monkeypatch, change):
    packet = batch_inputs["packet"]
    if change == "missing":
        packet.pop("accepted_decision_reference")
    elif change == "boolean_memory":
        packet["restore_budget"]["memory_mib"] = True
    elif change == "bad_image_id":
        packet["restore_budget"]["image_id"] = "tag"
    elif change == "missing_startup":
        packet["restore_budget"]["isolated_image_startup_qualification_reference"] = ""
    elif change == "bad_source_name":
        packet["decode_budget"]["source_dump_name"] = "../../other"
    elif change == "empty_projection":
        packet["oracle_projection"]["bytes"] = 0
    elif change == "extra_artifact":
        packet["capture_artifacts"]["extra"] = packet["capture_artifacts"]["files"]
    elif change == "oversize_metadata":
        packet["docker_metadata_peak_bytes"] = 128*MIB+1
    else:
        packet["expected_database_names"] = ["_supabase"]
    batch_inputs["packet_sha"] = batch_inputs["save"]()
    monkeypatch.setattr(mod, "_helper_cgroup_root", lambda: pytest.fail("invalid packet reaches kernel"))
    code, record = run_batch(batch_inputs)
    assert code == 2 and record["phase"] == "input"
    assert not (batch_inputs["inputs"]["state"] / ("batch-"+batch_inputs["packet_sha"])).exists()


def test_batch_plan_opens_no_source_or_kernel(batch_inputs, monkeypatch):
    monkeypatch.setattr(mod, "_helper_cgroup_root", lambda: pytest.fail("plan reaches kernel"))
    monkeypatch.setattr(mod, "_component_read", lambda *a, **kw: pytest.fail("plan reads capture artifact"))
    code, record = run_batch(batch_inputs, apply=False)
    assert code == 0 and record["restore_admitted"] is False and record["policy"]["site_measurements_verified"] is False


@pytest.mark.parametrize("resource_index", [0, 1, 2])
def test_batch_live_headroom_blocks_before_kernel_or_capture_reads(batch_inputs, monkeypatch, resource_index):
    values = [2304*MIB, 8*1024**3+4*1024**3+256*MIB, 32*MIB]
    values[resource_index] -= 1
    monkeypatch.setattr(mod, "_diagnostic_capacity", lambda: tuple(values))
    monkeypatch.setattr(mod, "_helper_cgroup_root", lambda: pytest.fail("failed headroom reaches cgroup"))
    monkeypatch.setattr(mod, "_component_read", lambda *a, **kw: pytest.fail("failed headroom reads capture"))
    code, record = run_batch(batch_inputs)
    assert code == 2 and record["error_code"] == "batch_initial_headroom_insufficient"
    assert not (batch_inputs["inputs"]["state"] / ("batch-"+batch_inputs["packet_sha"])).exists()


def prepared_batch_cleanup(data, monkeypatch, *, with_restore=False):
    operation = data["inputs"]["state"] / ("batch-"+data["packet_sha"])
    operation.mkdir(mode=0o700)
    monkeypatch.setattr(mod, "DIAGNOSTIC_STATE", operation)
    packet_path, packet_sha = mod._batch_put("batch.json", data["packet"])
    _, precheck_sha = mod._batch_put("precheck.json", {"synthetic": True})
    decode = {**data["packet"]["decode_budget"], "precheck_sha256": precheck_sha}
    decode_path, decode_sha = mod._batch_put("decode-budget.json", decode)
    decoded = operation / ("decoded-"+decode_sha+".dump")
    fd = os.open(decoded, os.O_RDWR | os.O_CREAT | os.O_EXCL, 0o600)
    identity = list(mod._diagnostic_file_identity(os.fstat(fd)))
    os.write(fd, b"partial-owned-data")
    os.close(fd)
    attempt = operation / ("decode-attempt-"+decode_sha+".json")
    attempt.write_bytes(b'{"state":"reserved_before_decode"}\n'+mod._batch_bytes({"state": "decoded_created", "identity": identity}))
    attempt.chmod(0o600)
    if with_restore:
        plan = copy.deepcopy(data["plan"])
        plan["databases"]["postgres"]["dump"]["path"] = str(decoded)
        _, sha = mod._batch_put("components.json", plan, maximum=512*1024)
        mod._batch_put("restore-budget.json", {**data["packet"]["restore_budget"],
            "precheck_sha256": precheck_sha, "components_plan_sha256": sha})
    guard = mod._BatchWrites(operation)
    return {"operation": operation, "packet_path": packet_path, "packet_sha": packet_sha,
            "decode_path": decode_path, "decoded": decoded, "attempt": attempt, "identity": identity,
            "helper": SimpleNamespace(writes=guard)}


@pytest.mark.parametrize("change", ["decode_budget", "restore_budget", "precheck", "components", "foreign_inode",
                                  "missing_identity", "failed_terminal", "hardlink"])
def test_batch_cleanup_rejects_forgery_and_preserves_unknown_file(batch_inputs, monkeypatch, change):
    data = prepared_batch_cleanup(batch_inputs, monkeypatch, with_restore=True)
    operation = data["operation"]
    if change in {"decode_budget", "restore_budget", "precheck", "components"}:
        leaf = {"decode_budget": "decode-budget.json", "restore_budget": "restore-budget.json",
                "precheck": "precheck.json", "components": "components.json"}[change]
        path = operation / leaf
        value = json.loads(path.read_bytes())
        value["unknown_authority"] = True
        private_json(path, value)
    elif change == "foreign_inode":
        foreign = operation / "foreign"
        foreign.write_bytes(b"keep foreign")
        foreign.chmod(0o600)
        foreign.replace(data["decoded"])
    elif change == "missing_identity":
        data["attempt"].write_bytes(b'{"state":"reserved_before_decode"}\n')
    elif change == "failed_terminal":
        with data["attempt"].open("ab") as stream:
            stream.write(mod._batch_bytes({"state": "terminal", "status": "blocked", "cleanup": "unverified_partial_retained"}))
    else:
        os.link(data["decoded"], batch_inputs["inputs"]["state"] / "foreign-alias")
    before = data["decoded"].read_bytes()
    with pytest.raises(mod.RestoreFailure):
        mod._batch_cleanup(data["packet_path"], data["packet_sha"], runner=lambda *a, **kw: pytest.fail("forged cleanup calls Docker"),
                           helper_envelope=data["helper"])
    assert data["decoded"].read_bytes() == before and batch_inputs["source"].exists()


def test_batch_cleanup_removes_only_durably_bound_owned_partial(batch_inputs, monkeypatch):
    data = prepared_batch_cleanup(batch_inputs, monkeypatch)
    result = mod._batch_cleanup(data["packet_path"], data["packet_sha"], runner=lambda *a, **kw: pytest.fail("no target reserved"),
                               helper_envelope=data["helper"])
    assert result["status"] == "passed" and not data["decoded"].exists()
    assert batch_inputs["source"].read_bytes() == batch_inputs["source_bytes"] and batch_inputs["inputs"]["dump"].exists()


@pytest.mark.parametrize("change", ["oversize", "symlink", "hardlink", "replacement", "extra", "directory", "anonymous"])
def test_batch_owned_disk_bounds_reject_unsafe_writes(tmp_path, change):
    directory = tmp_path / "new-operation"
    directory.mkdir(mode=0o700)
    guard = mod._BatchWrites(directory)
    path = directory / "batch.json"
    path.touch(mode=0o600)
    guard.check()
    files = []
    try:
        if change == "oversize":
            with path.open("wb") as stream:
                stream.truncate(16385)
        elif change == "symlink":
            path.unlink()
            path.symlink_to(tmp_path / "outside")
        elif change == "hardlink":
            os.link(path, tmp_path / "alias")
        elif change == "replacement":
            replacement = directory / "replacement"
            replacement.touch(mode=0o600)
            replacement.replace(path)
        elif change == "extra":
            (directory / "unknown").touch(mode=0o600)
        elif change == "directory":
            (directory / "docker-config-abcdefgh").mkdir(mode=0o700)
            (directory / "docker-config-abcdefgh" / "unknown").touch(mode=0o600)
        else:
            files = [tempfile.TemporaryFile(dir=directory) for _ in range(4)]
        with pytest.raises(mod.RestoreFailure):
            guard.check()
    finally:
        for stream in files:
            stream.close()


def test_native_cli_child_virtual_limit_and_closed_worker_control_fd(tmp_path, monkeypatch):
    # Real RLIMITs and exec only; simulated join is not native cgroup proof.
    fd = os.open(tmp_path / "worker-control", os.O_RDWR | os.O_CREAT, 0o600)
    helper = mod._DiagnosticHelperEnvelope(tmp_path / "unused", "0"*64)
    helper.worker_fd = fd
    monkeypatch.setattr(mod, "_helper_join", lambda control: os.write(control, str(os.getpid()).encode()))
    before = resource.getrlimit(resource.RLIMIT_AS)
    try:
        result = mod._diagnostic_run(["/usr/bin/python3", "-c", "import json,os,resource; "
            "print(json.dumps({'as':resource.getrlimit(resource.RLIMIT_AS),'file':resource.getrlimit(resource.RLIMIT_FSIZE),"
            "'worker_open':os.path.exists('/proc/self/fd/"+str(fd)+"')}))"], private_dir=tmp_path,
            check_capacity=lambda: None, helper_envelope=helper, timeout=5, env={})
        value = json.loads(result.stdout)
        expected = 8*1024**3 if before[1] == resource.RLIM_INFINITY else min(8*1024**3, before[1])
        assert value == {"as": [expected, expected], "file": [65536, 65536], "worker_open": False}
        assert (tmp_path / "worker-control").read_bytes().isdigit() and resource.getrlimit(resource.RLIMIT_AS) == before
    finally:
        os.close(fd)


@pytest.mark.parametrize("family", ["decoded", "decode-attempt", "attempt", "flight", "helper-terminal", "helper-cleanup"])
def test_batch_cleanup_rejects_wrong_family_digest_without_deleting(batch_inputs, monkeypatch, family):
    data = prepared_batch_cleanup(batch_inputs, monkeypatch)
    wrong = data["operation"] / (family+"-"+"a"*64+(".dump" if family=="decoded" else ".json"))
    if family == "decoded":
        data["decoded"].replace(wrong)
    elif family == "decode-attempt":
        data["attempt"].replace(wrong)
    else:
        wrong.write_bytes(b"foreign-reservation")
        wrong.chmod(0o600)
    before = wrong.read_bytes()
    with pytest.raises(mod.RestoreFailure, match="binding_failed"):
        mod._batch_cleanup(data["packet_path"], data["packet_sha"], runner=lambda *a, **kw: pytest.fail("unknown family invokes Docker"),
                           helper_envelope=data["helper"])
    assert wrong.read_bytes() == before and batch_inputs["source"].exists()


@pytest.mark.parametrize("loss", ["sigkill", "deadline", "limit_drift"])
def test_batch_detached_watchdog_cleans_partial_and_holds_global_lock(batch_inputs, helper_kernel, monkeypatch, loss):
    import fcntl

    # Own all children through a temporary subreaper; no real cgroup mutation.
    libc = ctypes.CDLL(None)
    previous = ctypes.c_int()
    assert libc.prctl(37, ctypes.byref(previous), 0, 0, 0) == 0
    assert libc.prctl(36, 1, 0, 0, 0) == 0
    state = batch_inputs["inputs"]["state"]
    ready, cleanup_waiting, release = state / "batch-controller-ready", state / "cleanup-waiting", state / "release-cleanup"
    real_cleanup = mod._batch_cleanup
    real_start = mod._DiagnosticHelperEnvelope.start
    def shortened(self):
        if loss == "deadline":
            self.work_deadline = time.monotonic()+0.8
        return real_start(self)
    def hold_cleanup(*args, **kwargs):
        cleanup_waiting.write_text(str(os.getpid()))
        end = time.monotonic()+5
        while not release.exists() and time.monotonic() < end:
            time.sleep(0.02)
        return real_cleanup(*args, **kwargs)
    def decode(_source, decoded, **_kwargs):
        os.write(decoded, b"synthetic-owned-partial")
        # Simulate an unresponsive native decoder/controller. The independently
        # owned watchdog must stop it even if the controller alarm is ignored.
        signal.signal(signal.SIGALRM, signal.SIG_IGN)
        if loss == "limit_drift":
            group = helper_kernel["kernel"] / ("costflow-recovery-"+batch_inputs["packet_sha"])
            (group / "cpu.max").write_text("max 100000")
        ready.write_text("durably-created")
        while True:
            time.sleep(0.02)
    monkeypatch.setattr(mod._DiagnosticHelperEnvelope, "start", shortened)
    monkeypatch.setattr(mod, "_batch_cleanup", hold_cleanup)
    monkeypatch.setattr(mod, "_bounded_decode", decode)
    controller = os.fork()
    if controller == 0:
        try:
            run_batch(batch_inputs, runner=BatchDocker(batch_inputs))
        finally:
            os._exit(2)
    watchdog = lock = None
    try:
        end = time.monotonic()+5
        while not ready.exists() and not cleanup_waiting.exists() and time.monotonic() < end:
            time.sleep(0.02)
        assert ready.exists() or loss == "limit_drift"
        if loss == "sigkill":
            os.kill(controller, signal.SIGKILL)
        assert os.waitpid(controller, 0)[1] == signal.SIGKILL
        while not cleanup_waiting.exists() and time.monotonic() < end:
            time.sleep(0.02)
        assert cleanup_waiting.exists()
        watchdog = int(cleanup_waiting.read_text())
        lock = os.open(state / "same-host-restore.lock", os.O_RDWR)
        with pytest.raises(BlockingIOError):
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        release.touch()
        assert os.waitpid(watchdog, 0)[1] == 0
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        operation = state / ("batch-"+batch_inputs["packet_sha"])
        result = json.loads((operation / ("helper-terminal-"+batch_inputs["packet_sha"]+".json")).read_bytes())
        assert result["status"] == "passed" and result["helper_groups_absent"] is True, result
        assert result["reason"] == {"sigkill": "controller_loss", "deadline": "helper_work_deadline",
                                    "limit_drift": "helper_control_changed"}[loss]
        assert not list(operation.glob("decoded-*")) and batch_inputs["source"].exists()
    finally:
        if lock is not None:
            os.close(lock)
        if watchdog is None and cleanup_waiting.exists():
            watchdog = int(cleanup_waiting.read_text())
        for pid in (controller, watchdog):
            if pid:
                try:
                    os.kill(pid, signal.SIGKILL)
                    os.waitpid(pid, 0)
                except (ChildProcessError, ProcessLookupError):
                    pass
        assert libc.prctl(36, previous.value, 0, 0, 0) == 0


def test_batch_outer_lock_replacement_is_blocked(tmp_path):
    outer = tmp_path / "private"
    outer.mkdir(mode=0o700)
    lock_path = outer / "same-host-restore.lock"
    fd = os.open(lock_path, os.O_RDWR | os.O_CREAT | os.O_EXCL, 0o600)
    operation = outer / "new-operation"
    operation.mkdir(mode=0o700)
    guard = mod._BatchWrites(operation, outer_lock_fd=fd, outer_directory=outer)
    try:
        guard.check()
        replacement = outer / "new-lock"
        replacement.touch(mode=0o600)
        replacement.replace(lock_path)
        with pytest.raises(mod.RestoreFailure, match="outer_lock_binding_changed"):
            guard.check()
    finally:
        os.close(fd)


def test_batch_lost_container_reservation_cannot_claim_cleanup(batch_inputs, monkeypatch):
    data = prepared_batch_cleanup(batch_inputs, monkeypatch, with_restore=True)
    budget_path = data["operation"] / "restore-budget.json"
    (data["operation"] / ("flight-"+hashlib.sha256(budget_path.read_bytes()).hexdigest()+".json")).touch(mode=0o600)
    with pytest.raises(mod.RestoreFailure, match="container_reservation_missing"):
        mod._batch_cleanup(data["packet_path"], data["packet_sha"], runner=lambda *a, **kw: pytest.fail("missing reservation"),
                           helper_envelope=data["helper"])
    assert data["decoded"].exists()


def test_batch_noncanonical_packet_rejected_before_operation(batch_inputs):
    batch_inputs["packet_sha"] = private_json(batch_inputs["packet_path"], batch_inputs["packet"])
    code, record = run_batch(batch_inputs, apply=False)
    assert code == 2 and record["error_code"] == "batch_canonical_bytes_required"
    assert not (batch_inputs["inputs"]["state"] / ("batch-"+batch_inputs["packet_sha"])).exists()


def test_batch_storage_or_bytecode_prerequisite_blocks_before_kernel(batch_inputs, monkeypatch):
    monkeypatch.setattr(mod.sys, "dont_write_bytecode", False)
    monkeypatch.setattr(mod, "_helper_cgroup_root", lambda: pytest.fail("unmet prerequisites reach cgroup"))
    code, record = run_batch(batch_inputs)
    assert code == 2 and record["error_code"] == "batch_no_bytecode_launcher_required"
    monkeypatch.setattr(mod.sys, "dont_write_bytecode", True)
    def bad_storage(**_kwargs):
        raise mod.RestoreFailure("diagnostic_storage_not_bound_to_root_budget")
    monkeypatch.setattr(mod, "_diagnostic_storage_binding", bad_storage)
    code, record = run_batch(batch_inputs)
    assert code == 2 and record["error_code"] == "diagnostic_storage_not_bound_to_root_budget"
    assert not (batch_inputs["inputs"]["state"] / ("batch-"+batch_inputs["packet_sha"])).exists()


def test_batch_remaining_wait_uses_absolute_cleanup_deadline(monkeypatch, tmp_path):
    # Do not wait in real time or adopt a process; prove no extra95s is granted.
    envelope = mod._DiagnosticHelperEnvelope(tmp_path / "unused", "0"*64, batch=True)
    envelope.pid, envelope.pipe, envelope.original_fd = 123, 5, 6
    envelope.deadline = 100
    monkeypatch.setattr(mod.time, "monotonic", lambda: 180)
    monkeypatch.setattr(mod, "_helper_join", lambda _fd: None)
    monkeypatch.setattr(mod.os, "write", lambda *_args: 1)
    monkeypatch.setattr(envelope, "close_pipe", lambda _fd: None)
    seen = []
    def wait(seconds):
        seen.append(seconds)
        raise mod.RestoreFailure("helper_watchdog_unresolved")
    monkeypatch.setattr(envelope, "wait_owned_child", wait)
    with pytest.raises(mod.RestoreFailure, match="watchdog_unresolved"):
        envelope.close()
    assert seen == [10]


def test_batch_public_defaults_use_private_parent_and_exact_vendor_bytes(inputs, monkeypatch):
    state = Path(tempfile.mkdtemp(prefix="costflow-batch-defaults-", dir=mod.ROOT.parent))
    operation = state / ("batch-"+"a"*64)
    operation.mkdir(mode=0o700)
    directory = state / "image-defaults"
    directory.mkdir(mode=0o700)
    vendor = mod.ROOT / "deployment/server-reference/vendor/supabase/pg15-image-defaults"
    created = []
    try:
        for relative in mod.SUPABASE_IMAGE_DEFAULTS:
            path = directory / relative
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            path.write_bytes((vendor / relative).read_bytes())
            path.chmod(0o644)
            created.append(path)
        monkeypatch.setattr(mod, "DIAGNOSTIC_STATE", operation)
        observed = mod._diagnostic_image_defaults(mod.SUPABASE_DIAGNOSTIC_IMAGE)
        assert observed and all(path.is_relative_to(directory) for path in observed.values())
        assert not list(operation.iterdir())
        (directory / "wal-g.conf").write_text("CHANGED-PUBLIC-INPUT")
        with pytest.raises(mod.RestoreFailure, match="defaults_unverified"):
            mod._diagnostic_image_defaults(mod.SUPABASE_DIAGNOSTIC_IMAGE)
    finally:
        for path in created:
            path.unlink()
        for path in sorted((p for p in directory.rglob("*") if p.is_dir()), key=lambda p: len(p.parts), reverse=True):
            path.rmdir()
        directory.rmdir()
        operation.rmdir()
        state.rmdir()


@pytest.mark.parametrize("failure", ["image_id", "volume", "startup", "root", "flight", "defaults"])
def test_batch_cached_image_and_public_defaults_fail_before_decode(batch_inputs, helper_kernel, monkeypatch, failure):
    docker = BatchDocker(batch_inputs)
    def image(command, **kwargs):
        result = docker(command, **kwargs)
        if failure == "image_id" and "{{.Id}}" in command:
            result.stdout = "sha256:"+"f"*64
        elif failure == "volume" and "{{json .Config.Volumes}}" in command:
            result.stdout = '{"/unbudgeted":{}}'
        elif failure == "startup" and "{{json .Config}}" in command:
            result.stdout = '{"Entrypoint":["sh"],"Cmd":["-c","different"]}'
        elif failure == "root" and "info" in command:
            result.stdout = "/unmeasured-disk"
        elif failure == "flight" and "ps" in command:
            result.stdout = CID
        return result
    if failure == "defaults":
        def missing(_image):
            raise mod.RestoreFailure("diagnostic_image_defaults_unverified")
        monkeypatch.setattr(mod, "_diagnostic_image_defaults", missing)
    monkeypatch.setattr(mod, "_bounded_decode", lambda *a, **kw: pytest.fail("image admission started decode"))
    code, record = run_batch(batch_inputs, runner=image)
    assert code == 2 and record["phase"] == "cached_image" and record["cleanup"]["status"] == "passed", record
    assert not any(call[1] in {"run", "exec", "rm"} for call in docker.calls)
    assert batch_inputs["source"].read_bytes() == batch_inputs["source_bytes"]


def test_fixed_source_package_namespace_imports_without_cache_or_execution(batch_inputs, tmp_path):
    package = tmp_path / "helper-source"
    scripts = package / "scripts"
    scripts.mkdir(parents=True, mode=0o700)
    for name in ("ops_backup_daily_diagnostics.py", "ops_same_host_restore_preflight.py", "phase9_local_dump_restore.py",
                 "staging_restore_binding.py", "server_rebuild_reference.py", "service_build_inputs.py"):
        (scripts / name).write_bytes((mod.ROOT / "scripts" / name).read_bytes())
    packet = copy.deepcopy(batch_inputs["packet"])
    packet["restore_budget"]["image"] = "supabase/postgres@sha256:af083ef64d0408c8f098ee6f5c364a59b26f36fbc0f3a334a62c5c1d57362e9b"
    packet_path = tmp_path / "packet.json"
    packet_path.write_bytes(mod._batch_bytes(packet))
    packet_path.chmod(0o600)
    foreign = tmp_path / "foreign-pythonpath" / "scripts"
    foreign.mkdir(parents=True)
    (foreign / "__init__.py").write_text("raise RuntimeError('foreign scripts package must never load')\n")
    result = subprocess.run([mod.sys.executable, "-I", "-B", "-S", str(scripts / "phase9_local_dump_restore.py"), "--same-host-batch",
        "--batch-json", str(packet_path), "--expected-batch-sha256", hashlib.sha256(packet_path.read_bytes()).hexdigest()],
        cwd=package, env={"PATH": "/usr/bin:/bin", "PYTHONPATH": str(foreign.parent)}, capture_output=True, timeout=10, check=True)
    record = json.loads(result.stdout)
    assert record["status"] == "planned" and record["restore_admitted"] is False
    probe = """
import os, sys
from pathlib import Path
assert sys.flags.isolated and sys.flags.dont_write_bytecode and sys.flags.no_site
def inert_import(event, args):
    if event in {"subprocess.Popen", "os.system", "os.posix_spawn", "socket.connect", "socket.bind",
                 "os.mkdir", "os.remove", "os.rename"}:
        raise AssertionError("import attempted execution or mutation: " + event)
    if event == "open" and args[2] & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND):
        raise AssertionError("import attempted file write")
sys.addaudithook(inert_import)
root = Path(sys.argv[1]).resolve()
sys.path.insert(0, str(root))
from scripts import server_rebuild_reference as reference, service_build_inputs as build
assert Path(reference.__file__).resolve() == root / "scripts/server_rebuild_reference.py"
assert Path(build.__file__).resolve() == root / "scripts/service_build_inputs.py"
assert Path(reference.service_inputs.__file__).resolve() == Path(build.__file__).resolve()
"""
    imported = subprocess.run([mod.sys.executable, "-I", "-B", "-S", "-c", probe, str(package)],
        cwd=foreign.parent, env={"PATH": "/usr/bin:/bin", "PYTHONPATH": str(foreign.parent)},
        capture_output=True, timeout=10)
    assert imported.returncode == 0, imported.stderr
    assert not list(package.rglob("__pycache__")) and not list(tmp_path.glob("batch-*"))

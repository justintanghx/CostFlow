import copy
import hashlib
import io
import json
import os
import subprocess
import tarfile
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

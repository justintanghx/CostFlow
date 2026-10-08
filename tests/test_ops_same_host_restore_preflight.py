import hashlib
import os
import stat
import tempfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts import ops_same_host_restore_preflight as mod
from scripts import production_deploy_gate as retained


def memory(available="1619664", swap="200"):
    return (f"MemTotal: 4194304 kB\nMemAvailable: {available} kB\n"
            f"SwapTotal: 2097152 kB\nSwapFree: {swap} kB\n").encode()


def capacity(available, used_percent=60):
    return SimpleNamespace(f_blocks=100*1024**3, f_bfree=(100-used_percent)*1024**3,
                           f_bavail=available, f_frsize=1)


def test_retains_existing_resource_constants():
    assert mod.MIN_ROOT_FREE_BYTES == retained.MIN_ROOT_FREE_BYTES
    assert mod.MAX_ROOT_USAGE_PERCENT == retained.MAX_ROOT_USAGE_PERCENT


def test_historic_resource_sample_stops_and_no_restore_is_admitted():
    record = mod.observe(read_meminfo=memory, statvfs=lambda path: capacity(13866549248))
    assert record["root"]["available_bytes"] == 13866549248
    assert record["root"]["free_floor_passed"] is False
    assert record["deployment_resource_floors_passed"] is False
    assert record["restore_admitted"] is False
    assert record["memory_bytes"]["SwapFree"] == 204800


@pytest.mark.parametrize("delta,passed", [(-1,False),(0,True),(1,True)])
def test_exact_root_floor(delta, passed):
    assert mod.root_capacity(capacity(mod.MIN_ROOT_FREE_BYTES+delta))["free_floor_passed"] is passed


@pytest.mark.parametrize("usage,passed", [(65,True),(66,False)])
def test_usage_floor(usage, passed):
    assert mod.root_capacity(capacity((100-usage)*1024**3, usage))["usage_floor_passed"] is passed


def test_passed_disk_floor_does_not_admit_a_restore_or_claim_docker_budget():
    paths=[]
    def statvfs(path):
        paths.append(path)
        return capacity(40*1024**3)
    record=mod.observe(read_meminfo=memory,statvfs=statvfs)
    assert paths == ["/"]
    assert record["deployment_resource_floors_passed"] is True
    assert record["restore_admitted"] is False
    assert record["docker_backing_store_verified"] is False
    assert record["container_or_database_created"] is False


@pytest.mark.parametrize("data", [b"", memory()+b"MemAvailable: 1 kB\n", memory("-1"),
    memory("999999999"), memory(swap="999999999"), memory()+b"x"*8192,
    memory().replace(b" kB",b" MB",1), memory()+b"\xff"])
def test_invalid_memory_observation_is_rejected(data):
    with pytest.raises((ValueError,UnicodeError)):
        mod.parse_meminfo(data)


@pytest.mark.parametrize("field,value", [("f_blocks",0),("f_frsize",0),
    ("f_bavail",-1),("f_bavail",True),("f_bavail",2**63),
    ("f_bfree",200*1024**3)])
def test_invalid_capacity_is_rejected(field,value):
    info=capacity(mod.MIN_ROOT_FREE_BYTES)
    setattr(info,field,value)
    with pytest.raises(ValueError):
        mod.root_capacity(info)


def test_arguments_fail_without_reading_or_forwarding_text(monkeypatch,capsys):
    def rejected():
        raise AssertionError("must not read")
    monkeypatch.setattr(mod,"observe",rejected)
    assert mod.main(["private-sentinel"]) == 1
    output=capsys.readouterr().out
    assert '"status":"blocked"' in output
    assert "private-sentinel" not in output


def test_inspection_is_literal_bounded_and_does_not_emit_content():
    calls=[]
    def reader(path,**options):
        calls.append((path,options))
        return {"bytes":174699150,"sha256":"a"*64,"stat_unchanged":True}, b"\x28\xb5\x2f\xfd", b"# private-sentinel pg_dump\n"
    record=mod.inspect_selected(reader=reader)
    assert {p for p,_ in calls} == {mod.DAILY,*mod.SCRIPTS.values(),*[p for p,_ in mod.CRONS.values()]}
    assert len(calls) == 5
    assert calls[0][1] == {"limit":256*1024**2}
    assert record["selected_daily"]["format"] == "zstd_magic"
    assert record["selected_daily"]["decoded_archive_readability_verified"] is False
    assert record["coverage"] == "unknown"
    assert "private-sentinel" not in str(record)


def test_all_selected_read_failures_are_visible_and_sanitized():
    def reader(*args,**kwargs):
        raise RuntimeError("private-sentinel")
    record=mod.inspect_selected(reader=reader)
    assert all(record[key]["status"] == "blocked" for key in
               ("selected_daily","backup_script","upload_script","root_cron","ubuntu_cron"))
    assert "private-sentinel" not in str(record)


def test_selected_schedule_fields_exclude_commands_secrets_and_unrelated_jobs():
    data=b'''TOKEN=private-sentinel
0 * * * * /opt/costflow/backup.sh --password private-sentinel
@daily /opt/costflow/onedrive-upload.sh
* * * * * /some/other-private-job
# 0 0 * * * /opt/costflow/backup.sh
'''
    result=mod.schedule_mentions(data)
    assert result == [{"script_kind":"backup","schedule_fields":["0","*","*","*","*"]},
                      {"script_kind":"upload","schedule_fields":["@daily"]}]
    assert "private" not in str(result)


def test_schedule_excess_is_rejected():
    with pytest.raises(ValueError):
        mod.schedule_mentions(b"0 * * * * /opt/costflow/backup.sh\n"*9)


def test_dump_format_does_not_claim_decompression_or_completion():
    def reader(path,**options):
        return {"bytes":10,"sha256":"a"*64,"stat_unchanged":True}, b"PGDMP", b"# no cron"
    daily=mod.inspect_selected(reader=reader)["selected_daily"]
    assert daily["format"] == "pg_custom_magic"
    assert daily["matches_forwarded_size"] is False
    assert daily["decoded_archive_readability_verified"] is False


def file_fixture(monkeypatch, *, mode=0o600, nlink=1, drift=False):
    info=SimpleNamespace(st_dev=1,st_ino=2,st_size=9,st_mtime_ns=3,st_ctime_ns=4,
                         st_uid=0,st_gid=0,st_mode=stat.S_IFREG|mode,st_nlink=nlink)
    changed=SimpleNamespace(**vars(info))
    changed.st_ctime_ns=5
    opens=[]
    closes=[]
    reads=iter([b"PGDMPtest",b""])
    stats=iter([info,changed if drift else info])
    root=SimpleNamespace(st_dev=1,st_ino=1,st_uid=0,st_gid=0,st_mode=stat.S_IFDIR|0o755)
    def open_file(path, flags, **kwargs):
        opens.append((path,flags,kwargs))
        return 10 if path == "/" else 11
    monkeypatch.setattr(mod.os,"open",open_file)
    monkeypatch.setattr(mod.os,"close",closes.append)
    monkeypatch.setattr(mod.os,"read",lambda fd,size:next(reads))
    monkeypatch.setattr(mod.os,"fstat",lambda fd:next(stats) if fd==11 else root)
    monkeypatch.setattr(mod.os,"stat",lambda *args,**kwargs:info)
    return opens,closes


def test_bounded_file_streams_and_returns_hash_without_copying_payload(monkeypatch):
    opens,closes=file_fixture(monkeypatch)
    facts,header,content=mod.bounded_file("/file",limit=10)
    assert facts == {"bytes":9,"sha256":hashlib.sha256(b"PGDMPtest").hexdigest(),"stat_unchanged":True}
    assert header == b"PGDMPtes" and content == b""
    assert opens[1][1] & mod.os.O_NOFOLLOW
    assert opens[1][1] & mod.os.O_NOATIME
    assert closes == [10,11,10]


@pytest.mark.parametrize("mode,nlink", [(0o620,1),(0o602,1),(0o600,2)])
def test_unsafe_selected_file_is_rejected_and_descriptors_close(monkeypatch,mode,nlink):
    _,closes=file_fixture(monkeypatch,mode=mode,nlink=nlink)
    with pytest.raises(ValueError):
        mod.bounded_file("/file",limit=10)
    assert closes == [11,10]


def test_selected_file_drift_is_rejected(monkeypatch):
    _,closes=file_fixture(monkeypatch,drift=True)
    with pytest.raises(ValueError):
        mod.bounded_file("/file",limit=10)
    assert closes == [11,10]


def test_reserved_blocks_follow_retained_deployment_usage_semantics():
    facts=mod.root_capacity(capacity(34*1024**3,65))
    assert facts["usage_percent"] == 66
    assert facts["usage_floor_passed"] is False


def test_unrelated_malformed_job_does_not_hide_selected_schedule():
    data=b'''0 * * * * /unrelated "broken quote
0 * * * * /opt/costflow/backup.sh
'''
    assert mod.schedule_mentions(data) == [{"script_kind":"backup","schedule_fields":["0","*","*","*","*"]}]


def test_bad_selected_schedule_keeps_verified_cron_hash():
    def reader(path,**options):
        return {"bytes":10,"sha256":"a"*64,"stat_unchanged":True},b"PGDMP",b'0 * * * * /opt/costflow/backup.sh "private-broken'
    facts=mod.inspect_selected(reader=reader)["root_cron"]
    assert facts["status"] == "cron_hash_observation"
    assert facts["sha256"] == "a"*64
    assert facts["schedule_parse_status"] == "blocked"
    assert "private-broken" not in str(facts)


@pytest.fixture
def native_files(monkeypatch):
    if os.getuid() not in (0,1000):
        pytest.skip("native fixture requires the approved filesystem UID policy")
    external=os.environ.get("COSTFLOW_TEST_NATIVE_FIXTURE_PARENT")
    if external:
        from scripts.ci_native_prerequisites import fixture_parent
        parent=fixture_parent(Path(external))
    else:
        parent=Path(__file__).resolve().parents[1]/".pytest_cache"
    parent.mkdir(exist_ok=True)
    # These small owned fixtures remain under ordinary7day test-output retention.
    directory=Path(tempfile.mkdtemp(prefix="samehost-native-",dir=parent))
    directory.joinpath("original").mkdir()
    file=directory/"original"/"input"
    file.write_bytes(b"PGDMPprivate-sentinel")
    # This executor's synthetic root directory is UID1000; map only that
    # descriptor's UID to the target's root0. Every real file/ancestor inode,
    # ownership, mode and race remains checked. Separate Docker3.10 fixtures
    # exercise the target root0 policy without this test-only remapping.
    root=os.stat("/")
    real_fstat=mod.os.fstat
    def fstat(fd):
        info=real_fstat(fd)
        if (info.st_dev,info.st_ino)==(root.st_dev,root.st_ino):
            return SimpleNamespace(st_dev=info.st_dev,st_ino=info.st_ino,
                                   st_uid=0,st_gid=info.st_gid,st_mode=info.st_mode)
        return info
    monkeypatch.setattr(mod.os,"fstat",fstat)
    return directory,file


def test_native_stable_file_hash_suppresses_content(native_files):
    _,file=native_files
    facts,header,content=mod.bounded_file(str(file),limit=100,owner=os.getuid())
    assert facts["sha256"] == hashlib.sha256(b"PGDMPprivate-sentinel").hexdigest()
    assert header == b"PGDMPpri" and content == b""
    assert "private-sentinel" not in str(facts)


@pytest.mark.parametrize("change", ["ancestor","leaf","growth"])
def test_native_identity_or_size_drift_fails(native_files,monkeypatch,change):
    directory,file=native_files
    original_read=mod.os.read
    changed=False
    def read(fd,size):
        nonlocal changed
        data=original_read(fd,size)
        if not changed and data:
            changed=True
            if change == "ancestor":
                file.parent.rename(directory/"renamed")
                file.parent.mkdir()
                file.write_bytes(b"PGDMPprivate-sentinel")
            elif change == "leaf":
                file.unlink()
                file.write_bytes(b"PGDMPprivate-sentinel")
            else:
                with file.open("ab") as stream:
                    stream.write(b"growth")
        return data
    monkeypatch.setattr(mod.os,"read",read)
    with pytest.raises(ValueError):
        mod.bounded_file(str(file),limit=100,owner=os.getuid())
    assert changed is True


@pytest.mark.parametrize("kind", ["symlink","hardlink","parent_symlink"])
def test_native_link_changes_are_rejected(native_files,kind):
    directory,file=native_files
    if kind == "hardlink":
        os.link(file,directory/"second")
    elif kind == "symlink":
        replacement=directory/"second"
        file.rename(replacement)
        file.symlink_to(replacement)
    else:
        file.parent.rename(directory/"renamed")
        file.parent.symlink_to(directory/"renamed",target_is_directory=True)
    with pytest.raises((ValueError,OSError)):
        mod.bounded_file(str(file),limit=100,owner=os.getuid())


def test_header_handles_short_reads(monkeypatch):
    file_fixture(monkeypatch)
    chunks=iter([b"P",b"G",b"DMPtest",b""])
    monkeypatch.setattr(mod.os,"read",lambda fd,size:next(chunks))
    facts,header,content=mod.bounded_file("/file",limit=10)
    assert header == b"PGDMPtes"
    assert facts["sha256"] == hashlib.sha256(b"PGDMPtest").hexdigest()
    assert content == b""

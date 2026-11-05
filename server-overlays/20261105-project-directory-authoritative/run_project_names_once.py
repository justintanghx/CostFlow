"""One reviewed server-operator invocation; no installed route, credential or grant."""
import fcntl
import hashlib
import json
import os
import pwd
import socket
import subprocess
import sys

IMAGE = "sha256:115a4676a445c9c0c64782a1af95c8846732128f9aa27f695573edacbcd9e53e"
STAGE = "/home/ubuntu/costflow-project-directory-authoritative-20261105-b3d29e5a"

INNER = r'''
import asyncio,hashlib,json,os,uuid
from datetime import datetime,timezone
from psycopg.types.json import Jsonb
from business_api.app import app
from business_api.api_source_nightly_schedule import (
    SourceClaim,LEASE_SECONDS,_claim_overlap_mutex,_server_configuration_operator)
from business_api.api_source_nightly_worker import _receipt
from business_api.api_source_staging import digest
from business_api.api_project_directory_capture import validate_project_directory_capture

SOURCE="project_master"
MODULE="b3d29e5a7d444145e7678ba01f008dee31638ad1dcc433562e6fa8c8c8b178b8"
ORIGIN="b2fc626d-6ea5-4293-abd5-e4e3c669b036"
ORIGIN_VERSION="1ff69a24c73ab520bdc39d24aafc33e0099124e0f6e3eed33eaa891101d1fe3a"
VERSION="357fe1d2c3783642af57e394b7854b27825e758ee0cc3dcf86c52a5c288a4da7"
CANDIDATES_HASH="40b5f6456cc6d7baf3668283b7db84dc383e84585ae872e1c3ecce24d8d3a1e5"
PREVIOUS="1e96128f-c1b1-580e-ae6c-af5281b5018a"
RID=str(uuid.uuid5(uuid.NAMESPACE_URL,"costflow:project-directory-authoritative:20261105:"+MODULE+":"+VERSION))

def emit(value):
    print(json.dumps(value,sort_keys=True,default=str),flush=True)

async def protection(cur):
    await cur.execute("select project_id,md5(row_to_json(t)::text) as row_hash from cloud_project_master t where org_id='local' order by project_id")
    masters=await cur.fetchall()
    await cur.execute('select md5(coalesce(string_agg(row_to_json(t)::text,\'\' order by record_id,"column"),\'\')) as hash,count(*) as count from cell_state t where org_id=\'local\'')
    cells=await cur.fetchone()
    await cur.execute("select md5(coalesce(string_agg(row_to_json(t)::text,'' order by row_id),'')) as hash,count(*) as count from split_rows t where org_id='local' and coalesce(is_user_modified,0)<>0")
    manual=await cur.fetchone()
    await cur.execute("select entity_type,entity_id,md5(manual_values::text) as manual_hash from business_api_entity_bindings where org_id='local' and manual_values<>'{}'::jsonb order by entity_type,entity_id")
    return {"masters":masters,"cells":cells,"manual_split":manual,"manual_bindings":await cur.fetchall()}

async def main():
    assert os.geteuid()==0,"root_operator_required"
    operator=_server_configuration_operator(json.loads(os.environ["COSTFLOW_SERVER_OPERATOR_CONTEXT"]))
    assert operator["unix_user"]=="ubuntu" and operator["unix_uid"]==1000
    assert hashlib.sha256(open("/app/business_api/api_project_directory_publication.py","rb").read()).hexdigest()==MODULE
    worker=app.state.project_directory_worker
    assert worker is not None and worker.source_id==SOURCE
    adapter=worker.collector.__self__
    schedule=app.state.scheduled_original_import_authorizer.__self__
    assert schedule is worker.schedule and schedule.repository is app.state.repository
    user=await adapter.resolve_actor()
    assert user is not None and user.user_id=="482de3e2-a55b-4437-b5ad-1027421fddaa"
    assert user.org_id=="local" and user.role in {"admin","super_admin"} and not user.force_password_change
    worker.user=user
    await schedule.require_backend_import_authorization(SOURCE,user=user)
    async with schedule.pool.connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute("set transaction read only")
            await cur.execute("select status,upload_payload,result from file_import_runs where run_id=%s and org_id=%s and import_type=%s",(ORIGIN,user.org_id,SOURCE))
            origin=await cur.fetchone()
            assert origin and origin["status"]=="succeeded"
            result=origin["result"]
            assert (result["captured_count"],result["applied_count"],result["pending_count"],result["source_version"])==(467,412,55,ORIGIN_VERSION)
            assert len(result["pending_review"])==55 and all(x["reason"]=="existing_identity_unproved_not_new" for x in result["pending_review"])
            expected_keys=sorted(x["source_key"] for x in result["pending_review"])
            packet=json.loads(bytes(origin["upload_payload"]))
            validate_project_directory_capture(packet)
            assert packet["source_version"]==ORIGIN_VERSION and len(packet["candidates"])==467
            original_candidates={digest(x["identity"]):x for x in packet["candidates"]}
            await cur.execute("select state,failure_code from business_api_source_schedule_slots where run_id=%s",(PREVIOUS,))
            previous=await cur.fetchone()
            assert previous and previous["state"]=="failed" and previous["failure_code"]=="qualification_failed"
            await cur.execute("select count(*) as count from file_import_runs where preview_metadata->'request'->'scheduled_authorization'->>'run_id'=%s",(PREVIOUS,))
            assert (await cur.fetchone())["count"]==0
    original_fetch=adapter.fetch_packet
    async def guarded_fetch(claim):
        fresh=await original_fetch(claim)
        validate_project_directory_capture(fresh)
        assert fresh["source_version"]==VERSION and digest(fresh["candidates"])==CANDIDATES_HASH,"authoritative_source_changed_stop"
        current={digest(x["identity"]):x for x in fresh["candidates"]}
        assert current.keys()==original_candidates.keys() and all(current[k]==original_candidates[k] for k in expected_keys),"fixed55_source_changed"
        async with schedule.pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute("set transaction read only")
                await cur.execute("select project_id,project_name,project_number,raw_json,revision,is_deleted from cloud_project_master where org_id=%s order by project_id",(user.org_id,))
                masters={r["project_id"]:r for r in await cur.fetchall()}
                selected,plan,pending=await adapter.publication._directory_selection(cur,user=user,payload={"source_version":VERSION},rows=fresh["candidates"],masters=masters,head=await adapter.publication.current_head(cur,user))
                new_keys=sorted(digest(x["identity"]) for x in plan["entries"] if x.get("new") is True)
                assert new_keys==expected_keys and not any("adoption" in x for x in plan["entries"]),"fixed55_identity_scope_changed"
                assert len(selected)==465 and {x["source_key"] for x in pending}=={"57a34f68a134c66a7894947ac06ebb5f61b2539c25f05be6a2f4d9d9456f5d8b","2a6226eaca50412225edf3e0c1685336b21515c376f6f1f868aae4f60b8e0ff0"},"unreviewed_existing_change"
        return fresh
    adapter.fetch_packet=guarded_fetch
    # This is a new, explicitly approved Unix-operator producer, not the
    # human-session request_update endpoint. Claim atomically under its original
    # source mutex so no ordinary consumer can race this bounded capture.
    async with schedule.pool.connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute("set local lock_timeout='100ms'")
            await schedule.require_backend_import_authorization(SOURCE,user=user,cursor=cur)
            await cur.execute("select *,clock_timestamp() as db_now from business_api_source_schedule_configs where org_id=%s and source_id=%s for share",(user.org_id,SOURCE))
            config=await cur.fetchone()
            assert config["enabled"] and config["publish_enabled"] and config["config_revision"]==4
            assert await _claim_overlap_mutex(cur,user.org_id),"source_overlap_busy"
            await schedule._head(cur,user.org_id,SOURCE)
            await cur.execute("select run_id,state from business_api_source_schedule_slots where org_id=%s and source_id=%s and run_id=%s for update",(user.org_id,SOURCE,RID))
            prior=await cur.fetchone()
            if prior:
                emit({"phase":"existing_request_do_not_repeat","request":prior});return
            await cur.execute("select exists(select 1 from business_api_source_schedule_slots where org_id=%s and state='running' and lease_until>clock_timestamp()) as busy",(user.org_id,))
            assert not (await cur.fetchone())["busy"],"source_running"
            await cur.execute("select to_regclass('public.business_api_schedule_slots') is not null as present")
            if (await cur.fetchone())["present"]:
                await cur.execute("select exists(select 1 from business_api_schedule_slots where org_id=%s and state='running' and lease_until>clock_timestamp()) as busy",(user.org_id,))
                assert not (await cur.fetchone())["busy"],"full_schedule_running"
            before=await protection(cur)
            emit({"phase":"before","request_id":RID,"protection":before,"expected_new_source_keys":expected_keys})
            claim_id=str(uuid.uuid4())
            await cur.execute("insert into business_api_source_schedule_slots (org_id,source_id,run_id,slot_date,config_revision,state,generation,claim_id,lease_until,trigger_key,trigger_kind,request_hash,requested_by,actor_session_id,grant_id,created_at) values(%s,%s,%s,(clock_timestamp() at time zone %s)::date,%s,'running',1,%s,clock_timestamp()+(%s*interval '1 second'),%s,'request',%s,%s,'',null,clock_timestamp()) returning slot_date",(user.org_id,SOURCE,RID,config["time_zone"],config["config_revision"],claim_id,LEASE_SECONDS,"request:"+RID,digest([user.org_id,SOURCE,RID,user.user_id]),user.user_id))
            date=(await cur.fetchone())["slot_date"]
            audit={"entry":"server_local_once","configuration_operator":operator,"source_id":SOURCE,"run_id":RID,"configured_by":user.user_id,"expected_origin_run_id":ORIGIN,"expected_source_version":VERSION,"prior_failed_before_import":PREVIOUS,"expected_new_count":55,"expected_new_keys_hash":digest(expected_keys),"existing_source_changes_deferred":2,"module_sha256":MODULE,"creates_session":False,"creates_delegation":False}
            await cur.execute("insert into business_mutations(audit_id,operation_id,diagnostics_id,user_id,entity_key,actor_session_id,operation,entity_type,entity_id,base_revision,revision,payload) values(%s,%s,%s,%s,%s,'','request_source_update','source_schedule_run',%s,0,1,%s)",(str(uuid.uuid4()),str(uuid.uuid4()),str(uuid.uuid4()),user.user_id,"source_schedule:"+SOURCE,RID,Jsonb(audit)))
            claim=SourceClaim(SOURCE,date,config["config_revision"],1,claim_id,RID)
    emit({"phase":"claimed","request_id":RID,"operator":operator,"uses_cloud_session":False})
    expected=None
    try:
        captured=await worker._guarded(worker.collector(claim),claim,seconds=3600)
        expected=_receipt(claim,captured)
        await worker._guarded(worker.publisher(claim=claim,captured=captured,receipt=expected,user=user,mark_published=schedule.mark_published),claim,seconds=300)
        saved=await schedule.published_receipt(claim,user=user)
        assert saved==expected,"publication_receipt_not_confirmed"
    except BaseException:
        saved=await schedule.published_receipt(claim,user=user)
        if expected is None or saved!=expected:
            await schedule.fail(claim,user=user,failure_code="qualification_failed",retryable=False)
            raise
    emit({"phase":"published","request_id":RID,"receipt":saved})
    async with schedule.pool.connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute("set transaction read only")
            await cur.execute("select run_id,status,result from file_import_runs where run_id=%s",(saved["batch_id"],))
            imported=await cur.fetchone()
            assert imported["status"]=="succeeded"
            result=imported["result"]
            assert (result["captured_count"],result["applied_count"],result["pending_count"])==(467,465,2)
            after=await protection(cur)
            old={r["project_id"]:r["row_hash"] for r in before["masters"]}
            now={r["project_id"]:r["row_hash"] for r in after["masters"]}
            changed_old=[k for k,v in old.items() if now.get(k)!=v]
            assert not changed_old,"existing_master_changed"
            assert len(now.keys()-old.keys())==55,"new_master_count_changed"
            assert before["cells"]==after["cells"] and before["manual_split"]==after["manual_split"] and before["manual_bindings"]==after["manual_bindings"],"protected_input_changed"
    emit({"phase":"verified","request_id":RID,"batch_id":saved["batch_id"],"captured":467,"applied":465,"pending":2,"new_master_count":55,"old_master_rows_unchanged":len(old),"protected_inputs_unchanged":True,"result":result})
asyncio.run(main())
'''


def main():
    assert os.geteuid() == 0 and os.environ.get("SUDO_USER") == "ubuntu"
    principal = pwd.getpwnam(os.environ["SUDO_USER"])
    assert principal.pw_uid == int(os.environ["SUDO_UID"]) == 1000
    operator = {"protocol": "server-local-source-configuration-v1", "transport": "ssh_sudo",
                "host": socket.gethostname(), "unix_user": principal.pw_name,
                "unix_uid": principal.pw_uid, "executor_uid": os.geteuid()}
    fd = os.open("/home/ubuntu/.costflow-production-write.lock", os.O_RDWR | os.O_NOFOLLOW)
    assert os.fstat(fd).st_ino == 570055
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        print('{"status":"busy","production_changed":false}')
        return 75
    try:
        for name in ("costflow-business-api", "costflow-projection-job-executor"):
            assert subprocess.check_output(["docker", "inspect", "--format", "{{.Image}}", name], text=True).strip() == IMAGE
        backup = "/home/ubuntu/backups/costflow-20261105-030001.sql.zst"
        assert os.path.getsize(backup) == 199268922
        check = hashlib.sha256()
        with open(backup, "rb") as stream:
            for chunk in iter(lambda: stream.read(1048576), b""):
                check.update(chunk)
        assert check.hexdigest() == "2c944a38d141cf721f19207caa1c2a682ec15f52209496253829d39efc32e4b3"
        path = STAGE + "/one-time-execution-v3.jsonl"
        out = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(out, "w") as receipt:
            p = subprocess.Popen(["docker", "exec", "-i", "-e", "COSTFLOW_SERVER_OPERATOR_CONTEXT=" + json.dumps(operator),
                                  "costflow-business-api", "python", "-B", "-"],
                                 stdin=subprocess.PIPE, stdout=receipt, stderr=subprocess.STDOUT, text=True)
            p.communicate(INNER)
        print(json.dumps({"exit": p.returncode, "receipt": path, "command_sha256": hashlib.sha256(INNER.encode()).hexdigest()}))
        with open(path) as receipt:
            for line in receipt:
                if '"phase": "before"' not in line:
                    print(line, end="")
        return p.returncode
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


if __name__ == "__main__":
    sys.exit(main())

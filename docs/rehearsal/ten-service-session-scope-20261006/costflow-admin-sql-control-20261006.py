import asyncio, hashlib, inspect, json, os, re, resource, secrets, signal, subprocess, sys, time
from pathlib import Path
from unittest.mock import patch
sys.path[:0]=[str(Path.cwd()),str(Path.cwd()/'scripts')]
import psycopg
from psycopg.rows import dict_row
from scripts import real_auth_stack as stack
from scripts import phase9_synthetic_api_rehearsal as runtime
from scripts import phase9_synthetic_migration_rehearsal as smoke
from scripts import phase9_local_dump_restore as restore
from business_api.compute_projection_jobs import ensure_required_projection_bootstrap_jobs,run_compute_projection_jobs
from business_api.postgres_pool import AsyncPostgresPool
from business_api.postgres_diagnostics_store import DiagnosticsRetentionWorker
from business_api.diagnostics_retention_scheduler import DiagnosticsRetentionScheduler
start=time.monotonic(); resource.setrlimit(resource.RLIMIT_AS,(1024**3,1024**3)); stages=[]
report={'schema':'costflow.cached_pg_admin_sql_control.v1','cached_image_id':smoke.IMAGE_ID,'maximum_containers':1,'memory_mib':768,'cpu_millicores':1000,'data_tmpfs_mib':512,'maximum_seconds':300,'controller_address_space_bytes':1024**3,'pulls':0,'published_ports':0,'production_calls':0,'provider_calls':0,'native_ten_service_qualified':False,'production_recovery_qualified':False,'exact_GoTrue_MFA_API_qualified_by_this_control':False,'full_ancestor_memory_admission_unverified':True,'source_script_sha256':{p:hashlib.sha256(Path(p).read_bytes()).hexdigest() for p in ('scripts/phase9_synthetic_api_rehearsal.py','scripts/phase9_synthetic_migration_rehearsal.py','tests/test_business_api_postgres_roundtrip.py')}}
owner=stack.OwnedStack({'postgres':smoke.IMAGE_ID}); owner.deadline=start+300
passwords={role:secrets.token_hex(24) for role in ('supabase_admin','costflow_business','supabase_auth_admin','authenticator','ai_gw','pgbouncer')}
class ProbeOwner:
    run_id=owner.run_id
    deadline=owner.deadline
    stage='setup'
    draining=False
    container_ids={}
    def set_stage(self,stage):
        self.stage=stage; stages.append(stage); owner.set_stage(stage)
    def verify_relays(self): owner.verify_relays()
    def exec_owned(self,service,*args):
        assert service=='db'
        return owner.docker('exec',self.container_ids['db'],*args)
    def wait_exec(self,service,args): self.exec_owned(service,*args); return 0
    def check(self):
        assert time.monotonic()<self.deadline,'bounded_sql_control_deadline'
        if self.draining: asyncio.run(drain())
probe=ProbeOwner()
async def drain():
    async with await psycopg.AsyncConnection.connect(business,row_factory=dict_row) as conn:
        async with conn.cursor() as cur: await ensure_required_projection_bootstrap_jobs(cur)
        await conn.commit()
        result=await run_compute_projection_jobs(conn,max_jobs=50,worker_id=owner.run_id)
        assert result.failed==0,'real_shipping_compute_job_failed'
        await conn.commit()
def timeout(_s,_f): raise TimeoutError('bounded_sql_control_deadline')
previous_handler=signal.signal(signal.SIGALRM,timeout); signal.setitimer(signal.ITIMER_REAL,300)
try:
    cached=owner.inspect('image',smoke.IMAGE_ID); assert cached['Id']==smoke.IMAGE_ID and (cached['Os'],cached['Architecture'])==('linux','amd64')
    owner.create_network(); owner.create('postgres',smoke.IMAGE,{'POSTGRES_USER':'supabase_admin','POSTGRES_DB':'postgres','POSTGRES_PASSWORD':passwords['supabase_admin']})
    cid=owner.inspect('container',owner.network+'-postgres')['Id']; probe.container_ids={'db':cid}
    ready=time.monotonic()+30
    while True:
        result=owner.runner(['docker','--host','unix:///var/run/docker.sock','exec',cid,'pg_isready','-U','supabase_admin','-h','127.0.0.1','-t','1'],capture_output=True,text=True,timeout=3,env=stack.clean_env())
        if result.returncode==0: break
        assert time.monotonic()<ready,'owned_pg_startup_deadline'; time.sleep(.2)
    port=owner.owned_loopback_port('postgres',5432)
    admin,business,pooler,seeded=runtime._ten_seed(probe,port,passwords)
    report['same_ten_seed_and_all_74_migrations_executed']=True
    report['seed_migration_result']={key:value for key,value in seeded.items() if key in ('status','ledger_rows','applied_count','applied_versions','already_applied','database')}
    with psycopg.connect(admin) as conn:
        conn.execute('set transaction read only')
        report['seed_sessions']={'rows':conn.execute('select count(*) from public.cloud_sessions').fetchone()[0],'unrevoked_rows':conn.execute('select count(*) from public.cloud_sessions where revoked_at is null').fetchone()[0],'UUID_ID_columns':conn.execute("select count(*) from information_schema.columns where table_schema='public' and table_name='cloud_sessions' and column_name in ('session_id','user_id') and data_type='uuid'").fetchone()[0],'nonnull_login_times':conn.execute('select count(*) from public.cloud_sessions where login_at is not null').fetchone()[0],'ledger_rows':conn.execute('select count(*) from public.phase9_shadow_migrations').fetchone()[0]}
    assert report['seed_sessions']=={'rows':2,'unrevoked_rows':2,'UUID_ID_columns':2,'nonnull_login_times':2,'ledger_rows':74}
    # Same retained restore fixture relation definitions; provider identity/MFA writes are modelled, not GoTrue execution.
    auth_definition=re.search('auth_relations_sql = f"""(.*?)"""',inspect.getsource(restore._ensure_restore_schemas),re.S).group(1).format(RESTORE_ROLE=restore.RESTORE_ROLE)
    with psycopg.connect(admin) as conn:
        conn.execute(auth_definition)
        conn.execute("alter table auth.users add column raw_app_meta_data jsonb not null default '{}'::jsonb")
        conn.execute("insert into auth.users(id,raw_app_meta_data) values ('30000000-0000-0000-0000-000000000001','{}'),('30000000-0000-0000-0000-000000000002','{\"role\":\"super_admin\"}'),('30000000-0000-0000-0000-000000000003','{\"role\":\"editor\"}')")
        conn.execute("insert into auth.mfa_factors(user_id,id,factor_type,status) values ('30000000-0000-0000-0000-000000000002','40000000-0000-0000-0000-000000000001','totp','verified')")
        conn.execute("insert into public.cloud_sessions(session_id,user_id) values ('50000000-0000-0000-0000-000000000001','30000000-0000-0000-0000-000000000001')")
    with psycopg.connect(business) as conn:
        # Same runtime role and logout UPDATE surface, without service_role/owner bypass.
        conn.execute("update public.cloud_sessions set revoked_at=now() where session_id='50000000-0000-0000-0000-000000000001' and user_id='30000000-0000-0000-0000-000000000001'")
    with psycopg.connect(admin) as conn:
        conn.execute('set transaction read only')
        rows,revoked=conn.execute('select count(*),bool_and(revoked_at is not null) from cloud_sessions').fetchone()
        users=conn.execute("select count(*) from auth.users where coalesce(raw_app_meta_data->>'role','') in ('super_admin','editor')").fetchone()[0]
        factors=conn.execute("select count(*) from auth.mfa_factors where factor_type='totp' and status='verified'").fetchone()[0]
        report['original_global_admin_SQL']={'session_rows':rows,'all_sessions_revoked':revoked,'operator_users':users,'verified_totp_factors':factors,'original_assertion_passed':rows==1 and revoked is True and users>=2 and factors==1,'failing_clauses':['session_rows_equals_1','all_sessions_revoked_true']}
        scoped=conn.execute("select count(*),bool_and(revoked_at is not null) from public.cloud_sessions where session_id='50000000-0000-0000-0000-000000000001' and user_id='30000000-0000-0000-0000-000000000001'").fetchone()
        report['protocol_session_scope']={'rows':scoped[0],'all_revoked':scoped[1]}
        report['retained_seed_sessions_after_protocol']={'rows':conn.execute("select count(*) from public.cloud_sessions where user_id='20000000-0000-0000-0000-000000000001'").fetchone()[0],'unrevoked_rows':conn.execute("select count(*) from public.cloud_sessions where user_id='20000000-0000-0000-0000-000000000001' and revoked_at is null").fetchone()[0]}
        report['session_time_and_type_checks']={'nonnull_login_at':conn.execute('select count(*) from public.cloud_sessions where login_at is not null').fetchone()[0],'nonnull_last_seen_at':conn.execute('select count(*) from public.cloud_sessions where last_seen_at is not null').fetchone()[0],'revocation_not_before_login':conn.execute('select bool_and(revoked_at>=login_at) from public.cloud_sessions where revoked_at is not null').fetchone()[0],'revocation_type':conn.execute("select data_type from information_schema.columns where table_schema='public' and table_name='cloud_sessions' and column_name='revoked_at'").fetchone()[0]}
        report['runtime_session_permissions']={'select_session_id':conn.execute("select has_column_privilege('costflow_business','public.cloud_sessions','session_id','SELECT')").fetchone()[0],'select_user_id':conn.execute("select has_column_privilege('costflow_business','public.cloud_sessions','user_id','SELECT')").fetchone()[0],'select_login_at':conn.execute("select has_column_privilege('costflow_business','public.cloud_sessions','login_at','SELECT')").fetchone()[0],'update_revoked_at':conn.execute("select has_column_privilege('costflow_business','public.cloud_sessions','revoked_at','UPDATE')").fetchone()[0],'insert':conn.execute("select has_table_privilege('costflow_business','public.cloud_sessions','INSERT')").fetchone()[0],'delete':conn.execute("select has_table_privilege('costflow_business','public.cloud_sessions','DELETE')").fetchone()[0]}
    assert (rows,revoked,users,factors)==(3,False,2,1)
    assert report['protocol_session_scope']=={'rows':1,'all_revoked':True}
    assert report['retained_seed_sessions_after_protocol']=={'rows':2,'unrevoked_rows':2}
    report['root_cause_reproduced']=True
    with patch.dict(os.environ,{'BUSINESS_API_POSTGRES_ASYNC_POOL_MAX_SIZE':'2','BUSINESS_COMPUTE_CONCURRENCY':'1'}):
        probe.draining=True
        flow=runtime._ten_worker_flow(probe,admin,business)
        probe.draining=False
        report['real_worker_flow']={'bootstrap_jobs':len(flow['bootstrap_jobs']),'import_expected_jobs':len(flow['expected_import_job_ids']),'total_jobs':len(flow['import_jobs']),'all_job_statuses_succeeded':all(j['status']=='succeeded' for j in flow['import_jobs']),'all_job_outputs_persisted':all(j['output_revision'] and j['finished_at'] and not j['last_error'] for j in flow['import_jobs']),'project_sql_total':flow['project_sql_total'],'project_provider_total':flow['project_provider_total'],'protected_before_sha256':flow['protected_before_sha256'],'protected_after_sha256':flow['protected_after_sha256'],'protected_state_unchanged':flow['protected_before_sha256']==flow['protected_after_sha256'],'frozen_worker_flow_oracles_passed':True,'execution':'same shipping bootstrap/lease/persisted-handler path, serial direct batches; no output/status fixture INSERTs'}
        async def retention():
            pool=AsyncPostgresPool(business,min_size=1,max_size=2,timeout_seconds=5,name='costflow-offline-retention')
            try:
                result=await DiagnosticsRetentionScheduler(DiagnosticsRetentionWorker(pool.acquire)).run_once()
                return result.to_public_dict()
            finally: await pool.close()
        report['real_retention_scheduler']=asyncio.run(retention())
        report['retention_SQL_oracle']=runtime._ten_retention(probe,admin)
    assert report['retention_SQL_oracle']=={'old_remaining':0,'current_remaining':1,'deleted_audit':1,'target':'staging'}
    report['status']='root_cause_and_following_SQL_oracles_verified'
except BaseException as error:
    report['status']='blocked'; report['exception_type']=type(error).__name__; report['failure_stage']=probe.stage
    report['failure_code']=str(error) if re.fullmatch('[a-zA-Z0-9_:.-]{1,160}',str(error)) else 'python_exception'
    if getattr(error,'sqlstate',None): report['sqlstate']=error.sqlstate
finally:
    signal.setitimer(signal.ITIMER_REAL,0); owner.cleanup_mode=True; owner.deadline=time.monotonic()+30
    report['cleanup']=owner.cleanup(); report['private_files_absent']=owner.private is None or not owner.private.exists(); report['elapsed_seconds']=time.monotonic()-start; report['stages_reached']=stages
    report['adaptations']=['Cached upstream PG15.8 replaces unavailable exact Supabase15.8 image; same retained OwnedStack bounds and private unpublished network.','Exact _ten_seed, retained UUID fixture and all numbered migrations executed unchanged.','Auth identity/MFA rows model completed provider writes using retained restore relation declarations plus raw_app_meta_data query column; this is SQL query reproduction, not native GoTrue/MFA API qualification.','Real shipping compute bootstrap/lease/handlers and retention scheduler run once serially on native cached PostgreSQL; original worker/retention assertions remain unchanged.']
    Path('/tmp/costflow-run37405593456-admin-sql-control.json').write_text(json.dumps(report,indent=2,default=str)+'\n')
    signal.signal(signal.SIGALRM,previous_handler)
    print(json.dumps(report,indent=2,default=str))
assert report['cleanup']['complete'] and report['private_files_absent']
assert report['status']=='root_cause_and_following_SQL_oracles_verified'

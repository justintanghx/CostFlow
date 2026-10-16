#!/usr/bin/env python3
"""Prepare retained real DDL; optional bounded apply ONLY to this isolated fixture DB."""
import ast,dataclasses,datetime,hashlib,json,os,re,sys,time
from pathlib import Path

SOURCE=Path('/source')
BACKEND=Path('/backend/phase9_local_dump_restore.py')
ROOT=Path(__file__).resolve().parent
if hashlib.sha256((SOURCE/'scripts/phase9_capture_business_restore_expected.py').read_bytes()).hexdigest()!='e4a2474b14730647839be0a3bd4362f0bd61f5568212a0cf805924f086daf520':
    raise ValueError('generator_capture_bytes')
sys.path[:0]=[str(SOURCE),str(SOURCE/'scripts')]
import phase9_capture_business_restore_expected as capture
import synthetic_population

def sha(b):return hashlib.sha256(b).hexdigest()
def utc():return datetime.datetime.now(datetime.timezone.utc).isoformat()

def persist_observed(directory,observed):
    """New real capture only: exact former hash serialization, no reconstruction/filtering."""
    if directory.is_symlink() or directory.stat().st_uid!=os.geteuid() or directory.stat().st_mode & 0o077:
        raise ValueError('artifact_parent')
    body=json.dumps(observed,sort_keys=True,separators=(',',':')).encode('utf-8')
    if len(body)>32*1024**2:raise ValueError('manifest_budget')
    path=directory/'capture-observed-manifest.json'
    fd=os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
    with os.fdopen(fd,'wb') as output:
        output.write(body);output.flush();os.fsync(output.fileno())
    dfd=os.open(directory,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
    try:os.fsync(dfd)
    finally:os.close(dfd)
    return {'file':path.name,'bytes':len(body),'sha256':sha(body),'mode':'0600','fsync_complete':True}
def declaration(table,path):
    raw=(SOURCE/path).read_bytes()
    match=re.search(r'^[ \t]*create table if not exists (?:public\.)?'+table+r'\s*\(.*?\n\s*\);',raw.decode(),re.I|re.S|re.M)
    assert match is not None
    return match.group(),{'table':table,'source':path,'source_sha256':sha(raw),'sql_sha256':sha(match.group().encode())}

def prepare():
    tables,manifest=capture.restore_contract('2.4.7-rc.1',root=SOURCE)
    assert len(tables)==119
    source=SOURCE/'tests/test_business_api_postgres_roundtrip.py'
    tree=ast.parse(source.read_text())
    constants=[node for node in ast.walk(tree) if isinstance(node,ast.Constant) and isinstance(node.value,str)
               and 'create table cloud_project_master(' in node.value]
    assert len(constants)==1
    baseline=constants[0].value
    steps=[{'label':'canonical_admin_schema','sql':(SOURCE/'admin_service/schema.sql').read_text(),'source':'admin_service/schema.sql'}]
    evidence=[{'source':'tests/test_business_api_postgres_roundtrip.py','source_sha256':sha(source.read_bytes()),
               'literal_start_line':constants[0].lineno,'literal_end_line':constants[0].end_lineno,'sql_sha256':sha(baseline.encode())}]
    # Exact seven retained baseline declarations from the original source's baseline_declarations().
    # Only DDL extraction is reused; no historical rehearsal main, container or acceptance tests run.
    for table,path in [('business_report_snapshots','business_api/sql/002_report_snapshots.sql'),
      ('cloud_account_requests','costflow/db.py'),('cloud_rescue_requests','costflow/db.py'),
      ('cloud_user_project_permissions','costflow/db.py'),('cloud_audit_log','admin_service/audit_sync.sql'),
      ('cloud_source_batches','tests/fixtures/synthetic_migration_086_legacy.sql'),
      ('cloud_source_rows','tests/fixtures/synthetic_migration_086_legacy.sql')]:
        sql,item=declaration(table,path);evidence.append(item);steps.append({'label':'retained_'+table,'sql':sql,'source':path})
    # The original fixture installs these before the retained legacy baseline.
    for version in ('001','003','007','010'):
        files=list((SOURCE/'business_api/sql').glob(version+'_*.sql'));assert len(files)==1
        steps.append({'label':'baseline_'+version,'sql':files[0].read_text(),'source':str(files[0].relative_to(SOURCE))})
    steps.append({'label':'retained_test_baseline','sql':baseline,'source':'tests/test_business_api_postgres_roundtrip.py'})
    for table,path in [('cloud_budget_import_batches','admin_service/cloud_sync_user_data.sql'),
      ('cloud_filter_synonyms','admin_service/cloud_sync_user_data.sql'),
      ('cloud_report_versions','admin_service/cloud_sync_user_data.sql'),('cloud_vendor_mapping','costflow/db.py')]:
        sql,item=declaration(table,path);evidence.append(item);steps.append({'label':'retained_'+table,'sql':sql,'source':path})
    migrations=[]
    for f in sorted((SOURCE/'business_api/sql').glob('*.sql')):
        m=re.fullmatch(r'([0-9]{3})_.+\.sql',f.name)
        if m and 1<=int(m[1])<=86:
            text=f.read_text().replace('\r\n','\n').replace('\r','\n')
            migrations.append({'version':m[1],'source':str(f.relative_to(SOURCE)),'sql':text,'sha256':sha(text.encode())})
    assert [m['version'] for m in migrations]==[f'{i:03d}' for i in range(1,87)]
    raw=BACKEND.read_bytes();assert sha(raw)=='5bd0e25adbdc27ef185de03f4975915ff8d8a1baa336f1f608b1807b87c758fe'
    auth=re.search(r'create table auth\.users \(id uuid\);.*?alter table auth\.mfa_factors owner to \{RESTORE_ROLE\};',raw.decode(),re.S)
    assert auth is not None
    auth_sql='create schema auth authorization supabase_admin;\n'+auth.group().replace('{RESTORE_ROLE}','supabase_admin')
    evidence.append({'source':'backend bdc6 scripts/phase9_local_dump_restore.py:_ensure_restore_schemas',
                     'source_sha256':sha(raw),'sql_sha256':sha(auth_sql.encode()),'boundary':'auth identity/MFA fields only; not a full GoTrue schema or MFA challenge qualification'})
    return tables,manifest,steps,migrations,auth_sql,evidence

def describe():
    tables,manifest,steps,migrations,auth_sql,evidence=prepare()
    return {'schema':'costflow.synthetic.ddl-fixture-definition.v1','generator_commit':'12282c3df25372aa21cd85d4205033948f4fd499',
       'generator_tree':'f16ab1abc104c9e0ddb1f7e56d9ef1298d375dd9','backend_commit':'bdc6a15d7cf2f55bb97d75b85010bb2df6058a07',
       'backend_tree':'5d352a5fe5b095a8c19331bb5d174bcdf604dfe2','release':'2.4.7-rc.1','business_tables':list(tables),
       'manifest':manifest,'permission_probes':len(capture._build_permission_probes(tables,capture.CAPTURE_SPEC)),
       'retained_steps':[{'label':s['label'],'source':s['source'],'sql_sha256':sha(s['sql'].encode())} for s in steps],
       'migrations':[{k:m[k] for k in ('version','source','sha256')} for m in migrations],'baseline_source_evidence':evidence,
       'blanket_grants_added':False,'rls_or_triggers_disabled':False,'auth_capture_schema_only':True,
       '30685_population_code_prepared':True,'30685_population_executed':False,
       'fixture_counts':{'active_sources':30685,'deleted_sources':6,'tree_nodes':92055,'leaf_rows':61370},
       'permission_cases':['runtime_source_read','rls_local_read_and_foreign_hidden','rls_local_insert_rolled_back',
           'rls_foreign_insert','acl_session_insert','acl_anon_flow_read','acl_authenticated_flow_read'],
       'complete_generator_restore_qualified':False}

def apply(*, database='costflow_shadow'):
    import psycopg
    from psycopg import sql
    r={'schema':'costflow.synthetic.ddl-fixture-execution.v1','utc_start':utc(),'stage':'input_binding','complete':False,
       'events':[],'cleanup':{},'full_generator_restore_started':False,'actual_30685_population':False}
    start=time.monotonic();connection=None
    try:
        if database not in ('costflow_shadow','postgres'):raise ValueError('fixture_database')
        tables,manifest,steps,migrations,auth_sql,evidence=prepare()
        assert psycopg.__version__=='3.2.3'
        pw=Path('/synthetic-password').read_text().strip()
        r['stage']='loopback_fixture_connect'
        connection=psycopg.connect(host='127.0.0.1',port=5432,dbname=database,user='postgres',password=pw,connect_timeout=3,autocommit=True)
        assert connection.execute("select current_database(),current_user,current_setting('server_version_num')").fetchone()==(database,'postgres','150008')
        assert connection.execute("select count(*) from pg_tables where schemaname='public'").fetchone()==(0,)
        connection.execute("set statement_timeout='10s'");connection.execute("set lock_timeout='1s'")
        connection.execute("set idle_in_transaction_session_timeout='15s'")
        connection.execute("set application_name='costflow-fresh-ddl-preflight'")
        r['stage']='fixture_roles'
        with connection.transaction():
            connection.execute(sql.SQL('create role costflow_business login nosuperuser nocreatedb nocreaterole noreplication nobypassrls password {}').format(sql.Literal(pw)))
            connection.execute('create role supabase_admin login superuser')
            connection.execute('create role costflow_synthetic_readers nologin nosuperuser nocreatedb nocreaterole noreplication nobypassrls')
            connection.execute('grant costflow_synthetic_readers to costflow_business')
            for role in ('anon','authenticated','service_role'):
                connection.execute(sql.SQL('create role {} nologin nosuperuser nocreatedb nocreaterole noreplication nobypassrls').format(sql.Identifier(role)))
            r['stage']='auth_identity_ddl';connection.execute(auth_sql)
            for step in steps:
                r['stage']=step['label'];t=time.monotonic();before=utc();connection.execute(step['sql'])
                r['events'].append({'stage':step['label'],'utc_start':before,'utc_end':utc(),'elapsed_seconds':time.monotonic()-t,'exit':0})
            r['stage']='migration_ledger';connection.execute('create table public.phase9_shadow_migrations(migration_version text primary key,filename text not null,sha256 text not null,applied_at timestamptz not null default now())')
            for migration in migrations:
                r['stage']='migration_apply';r['migration_version']=int(migration['version'])
                if time.monotonic()-start>75:raise TimeoutError
                t=time.monotonic();before=utc();connection.execute(migration['sql'])
                connection.execute('insert into public.phase9_shadow_migrations(migration_version,filename,sha256) values(%s,%s,%s)',
                    (migration['version'],Path(migration['source']).name,migration['sha256']))
                r['events'].append({'stage':'migration_apply','version':int(migration['version']),'utc_start':before,'utc_end':utc(),'elapsed_seconds':time.monotonic()-t,'exit':0})
            # Canonical shipped session ACL reconciled last, not test blanket grants.
            r['stage']='canonical_session_acl';connection.execute((SOURCE/'admin_service/schema.sql').read_text())
            r['stage']='synthetic_auth_rows'
            connection.execute("insert into auth.users(id) values ('00000000-0000-4000-8000-000000000001'),('00000000-0000-4000-8000-000000000002'),('00000000-0000-4000-8000-000000000003')")
            connection.execute("insert into auth.mfa_factors(user_id,id,factor_type,status) values ('00000000-0000-4000-8000-000000000001','00000000-0000-4000-8000-000000000011','totp','verified'),('00000000-0000-4000-8000-000000000002','00000000-0000-4000-8000-000000000012','totp','unverified')")
            r['stage']='synthetic_population_30685'
            r['population']=synthetic_population.populate(connection)
            if time.monotonic()-start>75:raise TimeoutError
            r['stage']='positive_negative_permissions'
            r['permission_cases']=synthetic_population.permissions(connection)
        r['stage']='capture_contract_precheck'
        spec=dataclasses.replace(capture.CAPTURE_SPEC,business_tables=tables,business_table_manifest=manifest)
        capture._begin_read_only_snapshot(connection)
        observed,counts=capture._capture_manifest(connection,spec)
        r['stage']='persist_real_observed_manifest'
        r['observed_manifest']=persist_observed(Path('/artifacts'),observed)
        assert counts['business_table_count']==119 and counts['permission_probe_count']==835
        assert counts['account_uuid_count']==3 and counts['mfa_identity_count']==2
        r['capture_counts']=counts;r['capture_manifest_sha256']=r['observed_manifest']['sha256']
        r['rls']={'enabled_count':sum(x['rls_enabled'] for x in observed['business_tables']),
                  'forced_count':sum(x['rls_forced'] for x in observed['business_tables'])}
        probes=observed['permission_probes'];r['permission_true_count']=sum(p['allowed'] for p in probes)
        r['source_rows']=connection.execute('select count(*) from source_transactions').fetchone()[0]
        r['database_size_bytes']=connection.execute('select pg_database_size(current_database())').fetchone()[0]
        r['memory_peak_bytes']=int(Path('/sys/fs/cgroup/memory.peak').read_text())
        connection.rollback();r['cleanup']['snapshot_rollback']=True
        if r['source_rows']!=30691:raise ValueError('real_source_rows')
        r.update(complete=True,stage='synthetic_population_and_capture_complete',actual_30685_population=True)
    except psycopg.Error as e:
        r['exception_category']='PsycopgError';r['sqlstate']=e.sqlstate if e.sqlstate in {'42501','42P01','42703','42804','23505','57014','55P03','25006','53300','54000'} else 'other'
    except TimeoutError:r['exception_category']='TotalDeadline'
    except (capture.CaptureInputError,capture.CaptureRuntimeError):r['exception_category']='CaptureRejected'
    except (AssertionError,OSError,ValueError,TypeError,KeyError):r['exception_category']='BoundaryRejected'
    finally:
        if connection:
            try:connection.rollback();r['cleanup']['rollback']=True
            except psycopg.Error:r['cleanup']['rollback']=False
            try:connection.close();r['cleanup']['close']=True
            except psycopg.Error:r['cleanup']['close']=False
        r.update(utc_end=utc(),elapsed_seconds=time.monotonic()-start)
        r['exit']=0 if r['complete'] and r['cleanup'].get('close') is True else 1
        print(json.dumps(r,ensure_ascii=False));return r['exit']

if __name__=='__main__':
    if sys.argv[1:]==['--describe']:print(json.dumps(describe(),ensure_ascii=False,indent=2))
    elif sys.argv[1:]==['--apply-isolated-fixture-30685']:raise SystemExit(apply())
    else:raise SystemExit(2)

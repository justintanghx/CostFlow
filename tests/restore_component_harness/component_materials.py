"""Local synthetic component intake. Retained backend readers/oracles, no production coverage fiction."""
import hashlib
import io
import json
import os
import re
import stat
import struct
import tarfile
from pathlib import Path

DATABASES={'postgres':'costflow_restore_business','_supabase':'costflow_restore_supabase','synthetic_extra':'costflow_restore_extra'}
ROLES={'postgres','costflow_business','costflow_synthetic_readers','anon','authenticated','service_role'}
COMPONENTS=('files','configuration','attachments')

# Linux access ACL v2: owner r--, named UID70 r--, owning group ---, mask r--,
# other ---. st_mode is 0440 because its group bits describe the ACL mask,
# NOT a grant to the owning group. No existing directory/file is chmodded.
DUMP_ACL_NAME='system.posix_acl_access'
TARGET_DUMP_ACL=struct.pack('<I',2)+b''.join(struct.pack('<HHI',tag,perm,uid) for tag,perm,uid in (
 (1,4,0xffffffff),(2,4,70),(4,0,0xffffffff),(16,4,0xffffffff),(32,0,0xffffffff)))

def stage_target_dumps(c,backend,plan):
 """Three private originals stay backend inputs; only sealed copies are mounted."""
 c.stage='target_dump_staging'
 if set(plan['databases'])!=set(DATABASES):raise ValueError('staging_database_inventory')
 directory=c.out/'target-dump-staging';directory.mkdir(mode=0o700)
 info=directory.lstat()
 if info.st_uid!=os.geteuid() or stat.S_IMODE(info.st_mode)!=0o700:raise ValueError('staging_directory')
 state={'directory':directory,'directory_identity':(info.st_dev,info.st_ino),'files':[]}
 c.target_dump_staging=state
 bindings={};receipt=[]
 for ordinal,(name,value) in enumerate(sorted(plan['databases'].items())):
  c.check();original=value['dump'];destination='/restore/components/'+str(ordinal)+'.dump'
  if value['target']!=DATABASES[name] or value['dump_location']!=destination:raise ValueError('staging_target_binding')
  # Original retained reader enforces owner,0600,nlink,no-follow,bytes and SHA.
  header,body=backend._component_read(original,maximum=256*1024**2,collect=True,check=c.check)
  if header!=b'PGDMP':raise ValueError('staging_dump_header')
  path=directory/(str(ordinal)+'.dump')
  fd=os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
  created=os.fstat(fd)
  state['files'].append({'path':path,'identity':(created.st_dev,created.st_ino)})
  with os.fdopen(fd,'wb') as stream:
   stream.write(body);stream.flush();os.fsync(stream.fileno())
   os.fchmod(stream.fileno(),0o400)
   os.fsync(stream.fileno())
   sealed=os.fstat(stream.fileno())
   if (not stat.S_ISREG(sealed.st_mode) or sealed.st_uid!=os.geteuid() or sealed.st_gid!=os.getegid()
       or sealed.st_nlink!=1 or stat.S_IMODE(sealed.st_mode)!=0o400):raise ValueError('staging_access_identity')
  staged=c.descriptor(path)
  if staged['bytes']!=original['bytes'] or staged['sha256']!=original['sha256']:raise ValueError('staging_copy_mismatch')
  # Recheck original after copying. Its descriptor and private permissions stay unchanged.
  backend._component_read(original,maximum=256*1024**2,check=c.check)
  bindings[destination]=path
  receipt.append({'database':name,'original':dict(original),'staging':staged,'uid':sealed.st_uid,
                  'gid':sealed.st_gid,'prepared_mode':'0400','sealed_mode':'0440','named_read_uid':70,'owning_group_permissions':0,
                  'other_permissions':0,'acl_sha256':digest(TARGET_DUMP_ACL),
                  'destination':destination,'readonly_bind':True})
 fd=os.open(directory,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
 try:os.fsync(fd)
 finally:os.close(fd)
 c.check();c.artifact(c.out/'target-dump-staging.json',c.json_bytes({'directory_mode':'0700','files':receipt}))
 return {'binds':bindings,'files':receipt}

def seal_target_dump_staging(directory,receipt):
 """Only existing fixed Python worker; its Docker userns maps the target UID70.

The command sandbox may map UID1000 only, so it must not attempt this ACL.
No original is mounted separately, chmodded, chowned or made world-readable.
"""
 if len(receipt['files'])!=3 or {v['database'] for v in receipt['files']}!=set(DATABASES):raise ValueError('staging_seal_inventory')
 if directory.is_symlink() or directory.stat().st_uid!=os.geteuid() or stat.S_IMODE(directory.stat().st_mode)!=0o700:raise ValueError('staging_seal_directory')
 for ordinal,item in enumerate(receipt['files']):
  if item['destination']!='/restore/components/'+str(ordinal)+'.dump':raise ValueError('staging_seal_destination')
  path=directory/(str(ordinal)+'.dump')
  fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW)
  try:
   info=os.fstat(fd)
   if (not stat.S_ISREG(info.st_mode) or info.st_uid!=os.geteuid() or info.st_uid!=item['uid'] or info.st_gid!=item['gid']
       or info.st_nlink!=1 or stat.S_IMODE(info.st_mode)!=0o400 or info.st_size!=item['staging']['bytes']):raise ValueError('staging_seal_identity')
   digest_=hashlib.sha256()
   while True:
    block=os.read(fd,1024**2)
    if not block:break
    digest_.update(block)
   if digest_.hexdigest()!=item['original']['sha256'] or item['original']['sha256']!=item['staging']['sha256']:raise ValueError('staging_seal_hash')
   os.setxattr(fd,DUMP_ACL_NAME,TARGET_DUMP_ACL,flags=os.XATTR_CREATE);os.fsync(fd)
   if stat.S_IMODE(os.fstat(fd).st_mode)!=0o440 or os.getxattr(fd,DUMP_ACL_NAME)!=TARGET_DUMP_ACL:raise ValueError('staging_seal_acl')
  finally:os.close(fd)
 return {'complete':True,'exit':0,'copies':3,'acl_sha256':digest(TARGET_DUMP_ACL),'named_read_uid':70,'other_permissions':0,'owning_group_permissions':0}

def verify_target_staging_seal(c,staging,result):
 expected={'complete':True,'exit':0,'copies':3,'acl_sha256':digest(TARGET_DUMP_ACL),'named_read_uid':70,'other_permissions':0,'owning_group_permissions':0}
 if result!=expected:raise ValueError('staging_seal_receipt')
 for item in staging['files']:
  path=Path(item['staging']['path']);info=path.lstat();actual=c.descriptor(path)
  if (not stat.S_ISREG(info.st_mode) or (info.st_uid,info.st_gid)!=(item['uid'],item['gid'])
      or stat.S_IMODE(info.st_mode)!=0o440 or info.st_nlink!=1 or actual!=item['staging']):raise ValueError('staging_seal_host_readback')

def verify_target_dump_readback(c,target,staging):
 """Default exec identity, never --user root; original backend checks still run."""
 c.stage='target_dump_staging_readback'
 if len(staging['files'])!=3 or {v['destination'] for v in staging['files']}!={'/restore/components/0.dump','/restore/components/1.dump','/restore/components/2.dump'}:raise ValueError('target_dump_inventory')
 identity=c.call(['exec',target,'sh','-c','id -u; id -g'],timeout=5).stdout
 if identity!=b'70\n70\n':raise ValueError('target_dump_reader_identity')
 for item in staging['files']:
  path=item['destination']
  measured=c.call(['exec',target,'stat','-c','%u|%g|%a|%s|%h','--',path],timeout=5).stdout
  if measured.strip()!=f"{item['uid']}|{item['gid']}|440|{item['staging']['bytes']}|1".encode():raise ValueError('target_dump_mode_identity')
  actual=c.call(['exec',target,'sha256sum','--',path],timeout=30).stdout.decode('ascii').strip()
  if actual!=item['staging']['sha256']+'  '+path:raise ValueError('target_dump_readback_hash')
  readonly=c.call(['exec',target,'sh','-c','test ! -w "$1"','read-only-dump',path],timeout=5,allow_nonzero=True)
  if readonly.returncode!=0:raise ValueError('target_dump_not_readonly')
 c.artifact(c.out/'target-dump-readback.json',c.json_bytes({'default_uid':70,'default_gid':70,'all_three_readable_and_hash_equal':True}))

def cleanup_target_dump_staging(c):
 """Called only after all owned containers are confirmed removed; originals retained."""
 state=getattr(c,'target_dump_staging',None)
 if state is None:return {'complete':True,'created':False}
 directory=state['directory'];info=directory.lstat()
 if ((info.st_dev,info.st_ino)!=state['directory_identity'] or not stat.S_ISDIR(info.st_mode)
     or info.st_uid!=os.geteuid() or stat.S_IMODE(info.st_mode)!=0o700):raise ValueError('staging_cleanup_directory')
 removed=0
 for item in state['files']:
  path=item['path'];info=path.lstat()
  if (path.parent!=directory or (info.st_dev,info.st_ino)!=item['identity'] or not stat.S_ISREG(info.st_mode)
      or info.st_uid!=os.geteuid() or info.st_nlink!=1):raise ValueError('staging_cleanup_identity')
  path.unlink();removed+=1
 directory.rmdir()
 return {'complete':True,'created':True,'removed_copies':removed,'originals_removed':False}

def q(value):return '"'+str(value).replace('"','""')+'"'
def lit(value):return "'"+str(value).replace("'","''")+"'"
def digest(raw):return hashlib.sha256(raw).hexdigest()

GLOBAL_FACTS="""SELECT json_build_object(
'roles',(SELECT json_agg(row_to_json(r) ORDER BY name) FROM (
 SELECT rolname name,rolsuper super,rolinherit inherit,rolcreaterole createrole,
 rolcreatedb createdb,rolcanlogin login,rolreplication replication,rolbypassrls bypassrls,
 rolconnlimit connlimit,rolvaliduntil::text validuntil,rolpassword password
 FROM pg_authid WHERE rolname !~ '^pg_' AND rolname<>'supabase_admin')r),
'memberships',(SELECT coalesce(json_agg(json_build_object('role',p.rolname,'member',c.rolname,'admin',m.admin_option,'grantor',g.rolname) ORDER BY p.rolname,c.rolname),'[]')
 FROM pg_auth_members m JOIN pg_roles p ON p.oid=m.roleid JOIN pg_roles c ON c.oid=m.member JOIN pg_roles g ON g.oid=m.grantor WHERE p.rolname !~ '^pg_' OR c.rolname !~ '^pg_'),
'settings',(SELECT coalesce(json_agg(json_build_object('role',r.rolname,'config',s.setconfig) ORDER BY r.rolname),'[]') FROM pg_db_role_setting s JOIN pg_roles r ON r.oid=s.setrole WHERE s.setdatabase=0)
)::text;"""
GLOBAL_ORACLE=GLOBAL_FACTS.replace('rolpassword password',"md5(coalesce(rolpassword,'')) password_digest").replace(")::text;",",'system_roles',(SELECT json_agg(row_to_json(z) ORDER BY name) FROM (SELECT rolname name,rolsuper,rolinherit,rolcreaterole,rolcreatedb,rolcanlogin,rolreplication,rolbypassrls,rolconnlimit,rolconfig FROM pg_roles WHERE rolname ~ '^pg_')z),'system_memberships',(SELECT json_agg(json_build_array(p.rolname,c.rolname,m.admin_option) ORDER BY p.rolname,c.rolname) FROM pg_auth_members m JOIN pg_roles p ON p.oid=m.roleid JOIN pg_roles c ON c.oid=m.member WHERE p.rolname ~ '^pg_' AND c.rolname ~ '^pg_'))::text;")
DB_FACTS="""SELECT json_build_object('owner',r.rolname,'encoding',pg_encoding_to_char(d.encoding),
'collate',d.datcollate,'ctype',d.datctype,'limit',d.datconnlimit,'allow',d.datallowconn,'template',d.datistemplate,
'tablespace',t.spcname,'comment',obj_description(d.oid,'pg_database'),
'acl',(SELECT json_agg(json_build_object('grantee',coalesce(g.rolname,'PUBLIC'),'grantor',h.rolname,'privilege',a.privilege_type,'grantable',a.is_grantable) ORDER BY coalesce(g.rolname,'PUBLIC'),a.privilege_type,a.is_grantable,h.rolname)
 FROM aclexplode(coalesce(d.datacl,acldefault('d',d.datdba)))a LEFT JOIN pg_roles g ON g.oid=a.grantee JOIN pg_roles h ON h.oid=a.grantor),
'settings',(SELECT coalesce(json_agg(json_build_object('role',coalesce(z.rolname,''),'config',s.setconfig) ORDER BY coalesce(z.rolname,'')),'[]') FROM pg_db_role_setting s LEFT JOIN pg_roles z ON z.oid=s.setrole WHERE s.setdatabase=d.oid)
)::text FROM pg_database d JOIN pg_roles r ON r.oid=d.datdba JOIN pg_tablespace t ON t.oid=d.dattablespace WHERE d.datname=current_database();"""
TABLES="SELECT n.nspname,c.relname FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace WHERE c.relkind='r' AND n.nspname IN ('public','auth') ORDER BY 1,2;"
SEQUENCES="SELECT n.nspname,c.relname FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace WHERE c.relkind='S' AND n.nspname IN ('public','auth') ORDER BY 1,2;"

def settings_sql(items,database=False):
 out=[]
 for item in items:
  role=item['role']
  if role and role not in ROLES:raise ValueError('setting_role')
  for setting in item['config']:
   key,value=setting.split('=',1)
   if re.fullmatch(r'[a-z][a-z0-9_]*',key) is None:raise ValueError('setting_name')
   if database:
    prefix='ALTER ROLE '+q(role)+' IN DATABASE {target_database}' if role else 'ALTER DATABASE {target_database}'
   else:
    if not role:raise ValueError('global_setting_role')
    prefix='ALTER ROLE '+q(role)
   out.append(prefix+' SET '+q(key)+' TO '+lit(value)+';')
 return out

def reconciled_globals(facts):
 if {r['name'] for r in facts['roles']}!=ROLES:raise ValueError('source_role_inventory')
 lines=[]
 flags=('super','inherit','createrole','createdb','login','replication','bypassrls')
 for role in facts['roles']:
  if any(type(role[k]) is not bool for k in flags) or type(role['connlimit']) is not int:raise ValueError('role_shape')
  parts=[('SUPERUSER' if k=='super' else k.upper()) if role[k] else 'NO'+('SUPERUSER' if k=='super' else k.upper()) for k in flags]
  parts+=['CONNECTION LIMIT '+str(role['connlimit'])]
  if role['password'] is not None:parts+=['PASSWORD '+lit(role['password'])]
  if role['validuntil'] is not None:parts+=['VALID UNTIL '+lit(role['validuntil'])]
  lines.append('CREATE ROLE '+q(role['name'])+' WITH '+' '.join(parts)+';')
 for member in facts['memberships']:
  if {member['role'],member['member'],member['grantor']}-ROLES:raise ValueError('bootstrap_membership_mapping')
  lines.append('GRANT '+q(member['role'])+' TO '+q(member['member'])+(' WITH ADMIN OPTION' if member['admin'] else '')+' GRANTED BY '+q(member['grantor'])+';')
 lines+=settings_sql(facts['settings'])
 return ('\n'.join(lines)+'\n').encode()

def metadata_sql(facts):
 if facts['owner'] not in ROLES or type(facts['limit']) is not int or facts['allow'] is not True or facts['template'] is not False:raise ValueError('database_metadata_mapping')
 lines=['ALTER DATABASE {target_database} OWNER TO '+q(facts['owner'])+';',
        'ALTER DATABASE {target_database} CONNECTION LIMIT '+str(facts['limit'])+';']
 # CONNECTION LIMIT is outside the retained metadata grammar; do not silently omit it.
 if facts['limit']!=-1:raise ValueError('nondefault_database_limit_unsupported')
 lines=lines[:1]
 for role in ['PUBLIC',*sorted(ROLES)]:lines.append('REVOKE ALL ON DATABASE {target_database} FROM '+('PUBLIC' if role=='PUBLIC' else q(role))+';')
 for acl in facts['acl']:
  if acl['grantee'] not in ROLES|{'PUBLIC'} or acl['grantor']!=facts['owner'] or acl['privilege'] not in ('CONNECT','CREATE','TEMPORARY'):raise ValueError('database_acl_mapping')
  lines.append('GRANT '+acl['privilege']+' ON DATABASE {target_database} TO '+('PUBLIC' if acl['grantee']=='PUBLIC' else q(acl['grantee']))+(' WITH GRANT OPTION' if acl['grantable'] else '')+';')
 lines+=settings_sql(facts['settings'],database=True)
 if facts['comment'] is not None:lines.append('COMMENT ON DATABASE {target_database} IS '+lit(facts['comment'])+';')
 return ('\n'.join(lines)+'\n').encode()

def database_oracle(tables):
 if not tables:raise ValueError('empty_database_oracle')
 pieces=[]
 for schema,name in tables:
  if schema not in ('public','auth') or re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*',name) is None:raise ValueError('oracle_table')
  table=q(schema)+'.'+q(name)
  pieces.append("SELECT "+lit(schema+'.'+name)+" name,count(*) rows,encode(sha256(convert_to(coalesce(string_agg(h,'' ORDER BY h),''),'UTF8')),'hex') hash FROM (SELECT encode(sha256(convert_to(to_jsonb(t)::text,'UTF8')),'hex')h FROM "+table+" t OFFSET 0)x")
 # The JSON metadata SELECT is retained as a scalar; database names are intentionally mapped, not compared literally.
 meta='('+DB_FACTS.rstrip(';')+')::jsonb'
 sql="SELECT jsonb_build_object('tables',(SELECT jsonb_agg(to_jsonb(r) ORDER BY name) FROM ("+' UNION ALL '.join(pieces)+")r),'database_metadata',"+meta+")::text;"
 if len(sql.encode())>65536:raise ValueError('oracle_sql_budget')
 return sql.encode()

def collect(c,backend,source,directory):
 """Only our isolated source ID. All SELECT output is private material, not a public log."""
 c.stage='source_materials'
 def sql(db,body):return c.sql(source,db,body,role='postgres',private=True)
 def artifact(name,body):return c.artifact(directory/name,body)
 def oracle(name,body,raw):
  evidence=artifact(name+'-oracle-source.raw',raw)
  return {'sql':artifact(name+'-oracle.sql',body),'expected_stdout_sha256':evidence['sha256'],'source_sha256':evidence['sha256']}
 fence_before=sql('postgres',b"SELECT count(*) FROM pg_stat_activity WHERE backend_type='client backend' AND pid<>pg_backend_pid();")
 if fence_before.strip()!=b'0':raise ValueError('source_not_quiescent')
 globals_raw=c.call(['exec',source,'pg_dumpall','-U','postgres','--globals-only'],timeout=30,private=True).stdout
 global_facts=json.loads(sql('postgres',GLOBAL_FACTS.encode()))
 reconcile=artifact('globals.reconciled.sql',reconciled_globals(global_facts))
 globals_={'raw':artifact('globals.raw.sql',globals_raw),'reconciled_sql':reconcile,'oracle':oracle('globals',GLOBAL_ORACLE.encode(),sql('postgres',GLOBAL_ORACLE.encode()))}
 databases={};dumps={};seq_inventory={}
 for ordinal,(name,target) in enumerate(DATABASES.items()):
  if name=='postgres':dump=directory.parent/'primary.dump'
  else:
   dump=directory/(name.lstrip('_')+'.dump')
   c.artifact(dump,c.call(['exec',source,'pg_dump','-U','postgres','-d',name,'--format=custom','--compress=0','--no-password'],timeout=120,private=True,output_limit=256*1024**2).stdout)
  descriptor=c.descriptor(dump);dumps[name]=descriptor
  tables=[line.split('|') for line in sql(name,TABLES.encode()).decode().splitlines()]
  body=database_oracle(tables);value=oracle(name,body,sql(name,body))
  if name=='postgres':value['source_sha256']=c.descriptor(directory.parent/'expected.json')['sha256']
  facts=json.loads(sql(name,DB_FACTS.encode()));sequences=[]
  for line in sql(name,SEQUENCES.encode()).decode().splitlines():
   schema,sequence=line.split('|')
   if re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*',sequence) is None:raise ValueError('sequence_name')
   last,called=sql(name,('SELECT last_value::text,is_called::text FROM '+q(schema)+'.'+q(sequence)+';').encode()).decode().strip().split('|')
   sequences.append({'schema':schema,'name':sequence,'last_value':int(last),'is_called':called=='true'})
  if not sequences:raise ValueError('missing_sequence_fixture')
  seq_inventory[name]=sequences
  databases[name]={'target':target,'dump':descriptor,'metadata_sql':artifact(name+'-metadata.sql',metadata_sql(facts)),
                   'oracle':value,'sequence_values':artifact(name+'-sequences.json',c.json_bytes({'schema':'costflow.fenced_sequence_values.v1','database':name,'sequences':sequences}))}
 if sum(v['bytes'] for v in dumps.values())>512*1024**2:raise ValueError('aggregate_dump_budget')
 archives={};inventory=[]
 for component in COMPONENTS:
  # Real isolated source files, followed by actual metadata/content readback before archiving.
  script='umask 077; mkdir -p /recovery/'+component+'/settings; printf "synthetic-'+component+'\\n" > /recovery/'+component+'/settings/fixture.conf; chmod 750 /recovery/'+component+'/settings; chmod 640 /recovery/'+component+'/settings/fixture.conf'
  c.call(['exec','--user','0:0',source,'sh','-c',script],timeout=5)
  raw=c.call(['exec','--user','0:0',source,'tar','-C','/recovery/'+component,'-cf','-','settings'],timeout=5,private=True).stdout
  descriptor=artifact(component+'.tar',raw)
  members,total=backend._component_archive(descriptor,maximum_bytes=1024**2,check=c.check)
  for member in members:
   path='/recovery/'+component+'/'+member['name']
   actual=c.call(['exec','--user','0:0',source,'stat','-c','%u|%g|%a|%s','--',path],timeout=5).stdout.decode().strip().split('|')
   if actual[:3]!=[str(member['uid']),str(member['gid']),format(member['mode'],'o')]:raise ValueError('source_file_metadata')
   if not member['directory']:
    sha=c.call(['exec','--user','0:0',source,'sha256sum','--',path],timeout=5).stdout.decode().split()[0]
    if int(actual[3])!=member['bytes'] or sha!=member['sha256']:raise ValueError('source_file_content')
   inventory.append({'component':component,**{k:v for k,v in member.items() if k!='payload'}})
  archives[component]=descriptor
 fence_after=sql('postgres',b"SELECT count(*) FROM pg_stat_activity WHERE backend_type='client backend' AND pid<>pg_backend_pid();")
 if fence_after.strip()!=b'0':raise ValueError('source_not_quiescent')
 mapping=artifact('bootstrap-mapping.json',c.json_bytes({'source_executor':'supabase_admin','target_executor':'supabase_admin','preserve_target_executor':True,'reconciled_roles':sorted(ROLES),'raw_globals_retained':True}))
 plan={'schema':'costflow.local_synthetic_components.v1','globals':globals_,'databases':databases,'archives':archives,
       'file_inventory':sorted(inventory,key=lambda v:(v['component'],v['name'])),'file_tmpfs_mib':16,'maximum_expanded_file_bytes':1024**2,
       'business_manifest_sha256':c.descriptor(directory.parent/'expected.json')['sha256'],'bootstrap_mapping':mapping,
       'source_fence':{'before_client_count':0,'after_client_count':0,'network_none_verified':True},
       'production_transfer_or_coverage_assertions':False}
 artifact('local-component-plan.json',c.json_bytes(plan))
 return plan

def validate_local_plan(backend,plan,check):
 """No fake external transfer assertions. All retained component intake checks are applied."""
 keys={'schema','globals','databases','archives','file_inventory','file_tmpfs_mib','maximum_expanded_file_bytes','business_manifest_sha256','bootstrap_mapping','source_fence','production_transfer_or_coverage_assertions'}
 if set(plan)!=keys or plan['schema']!='costflow.local_synthetic_components.v1' or plan['production_transfer_or_coverage_assertions'] is not False:raise ValueError('local_plan_shape')
 plan_hash=digest((json.dumps(plan,ensure_ascii=False,indent=2)+'\n').encode())
 if set(plan['databases'])!=set(DATABASES) or set(plan['archives'])!=set(COMPONENTS) or plan['file_tmpfs_mib']!=16 or plan['maximum_expanded_file_bytes']!=1024**2:raise ValueError('complete_component_inventory')
 if (type(plan['source_fence']) is not dict or set(plan['source_fence'])!={'before_client_count','after_client_count','network_none_verified'}
     or any(type(plan['source_fence'][k]) is not int or plan['source_fence'][k]!=0 for k in ('before_client_count','after_client_count'))
     or plan['source_fence']['network_none_verified'] is not True):raise ValueError('source_fence')
 mapping=backend._component_record(Path(plan['bootstrap_mapping']['path']),plan['bootstrap_mapping']['sha256'])
 if mapping!={'source_executor':'supabase_admin','target_executor':'supabase_admin','preserve_target_executor':True,'reconciled_roles':sorted(ROLES),'raw_globals_retained':True}:raise ValueError('bootstrap_mapping')
 if sum(value['dump']['bytes'] for value in plan['databases'].values())>512*1024**2:raise ValueError('aggregate_dump_budget')
 def oracle(value):
  if set(value)!={'sql','source_sha256','expected_stdout_sha256'} or any(re.fullmatch('[0-9a-f]{64}',value[k]) is None for k in ('source_sha256','expected_stdout_sha256')):raise ValueError('oracle_shape')
  value['sql_bytes']=backend._component_sql(value['sql'],kind='oracle',check=check)
 globals_=plan['globals']
 if set(globals_)!={'raw','reconciled_sql','oracle'}:raise ValueError('globals_shape')
 backend._component_read(globals_['raw'],maximum=16*1024**2,check=check)
 globals_['sql_bytes']=backend._component_sql(globals_['reconciled_sql'],kind='globals',check=check);oracle(globals_['oracle'])
 binds={}
 for ordinal,(name,value) in enumerate(sorted(plan['databases'].items())):
  if set(value)!={'target','dump','metadata_sql','oracle','sequence_values'} or value['target']!=DATABASES[name]:raise ValueError('database_mapping')
  if backend._component_read(value['dump'],maximum=256*1024**2,check=check)[0]!=b'PGDMP':raise ValueError('dump_header')
  value['metadata_bytes']=backend._component_sql(value['metadata_sql'],kind='metadata',check=check);oracle(value['oracle'])
  if name=='postgres' and value['oracle']['source_sha256']!=plan['business_manifest_sha256']:raise ValueError('primary_manifest_binding')
  record=backend._component_record(Path(value['sequence_values']['path']),value['sequence_values']['sha256'])
  if set(record)!={'schema','database','sequences'} or record['schema']!='costflow.fenced_sequence_values.v1' or record['database']!=name or not record['sequences']:raise ValueError('sequence_shape')
  seen=set()
  for row in record['sequences']:
   if set(row)!={'schema','name','last_value','is_called'} or row['schema'] not in ('public','auth') or re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*',row['name']) is None or type(row['last_value']) is not int or not -(2**63)<=row['last_value']<2**63 or type(row['is_called']) is not bool or (row['schema'],row['name']) in seen:raise ValueError('sequence_value')
   seen.add((row['schema'],row['name']))
  value.update(sequences=record['sequences'],dump_location='/restore/components/'+str(ordinal)+'.dump')
  binds[value['dump_location']]=Path(value['dump']['path'])
 archive_members={};inventory=[];expanded=0
 for component,descriptor in plan['archives'].items():
  members,size=backend._component_archive(descriptor,maximum_bytes=1024**2,check=check)
  if not members:raise ValueError('empty_component')
  archive_members[component]=members;expanded+=size
  inventory.extend({'component':component,**{k:v for k,v in row.items() if k!='payload'}} for row in members)
 if expanded>1024**2 or sorted(inventory,key=lambda v:(v['component'],v['name']))!=plan['file_inventory']:raise ValueError('file_inventory')
 plan.update(binds=binds,archive_members=archive_members,plan_sha256=plan_hash)
 return plan

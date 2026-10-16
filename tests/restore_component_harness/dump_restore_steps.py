"""Preparatory phase calls only; no CLI, container creation, or automatic execution.

The future outer controller must retain the freshly built source, create and
verify a separate target, preserve traces, then clean both using reviewed v2
ownership handling. Original fixed backend admission is NOT claimed here.
"""
import hashlib
import importlib.util
import json
import os
import re
import sys
from pathlib import Path
from urllib.parse import urlsplit

SOURCE=Path('/source')
BACKEND=Path('/backend/phase9_local_dump_restore.py')
PINS={
 'scripts/phase9_capture_business_restore_expected.py':'e4a2474b14730647839be0a3bd4362f0bd61f5568212a0cf805924f086daf520',
 'scripts/phase9_local_dump_restore.py':'6d053c41123bba1bd3626e57042f0d0891dc12cf934e4301061b5412d1c99c36',
 'scripts/staging_restore_binding.py':'4ca87c54f13ef1ec99a53953712981c789f15c5b16f1b6d51beef7f8fbe0d390',
}
BACKEND_SHA='5bd0e25adbdc27ef185de03f4975915ff8d8a1baa336f1f608b1807b87c758fe'
SOURCE_ARCHIVE_SHA='f12b445446eb4bc0b8848d1af3d2185eb55d88f1bc548e16ab43a66965c97100'
COMMIT='12282c3df25372aa21cd85d4205033948f4fd499'
TREE='f16ab1abc104c9e0ddb1f7e56d9ef1298d375dd9'
GNU_LOADER='/gnu/lib64/ld-linux-x86-64.so.2'
GNU_LIBS='/gnu/lib/x86_64-linux-gnu:/gnu/usr/lib/x86_64-linux-gnu'

def explicit_gnu_timeout(original_startup):
 """Render native path only; input is original _diagnostic_startup output.

No image/entrypoint is inferred here. Runtime startup remains unqualified.
"""
 values=list(original_startup)
 if len(values)<4 or values[:2]!=['--signal=TERM','--kill-after=5s'] or re.fullmatch(r'[1-9][0-9]{0,3}s',values[2]) is None or int(values[2][:-1])>1200:raise ValueError('startup_budget')
 return [GNU_LOADER,'--library-path',GNU_LIBS,'/gnu/usr/bin/timeout',*values]

def file_sha(path):
 digest=hashlib.sha256()
 with Path(path).open('rb') as stream:
  for chunk in iter(lambda:stream.read(1024*1024),b''):digest.update(chunk)
 return digest.hexdigest()

def load_originals():
 for name,digest in PINS.items():
  if file_sha(SOURCE/name)!=digest:raise ValueError('source_bytes')
 if file_sha(BACKEND)!=BACKEND_SHA:raise ValueError('backend_bytes')
 sys.path.insert(0,str(SOURCE))
 from scripts import phase9_capture_business_restore_expected as capture
 from scripts import phase9_local_dump_restore as generation_runner
 if Path(capture.__file__).resolve()!=(SOURCE/'scripts/phase9_capture_business_restore_expected.py').resolve():raise ValueError('capture_import_origin')
 if Path(generation_runner.__file__).resolve()!=(SOURCE/'scripts/phase9_local_dump_restore.py').resolve():raise ValueError('generation_runner_origin')
 spec=importlib.util.spec_from_file_location('exact_restore_backend_bdc6',BACKEND)
 backend=importlib.util.module_from_spec(spec);sys.modules[spec.name]=backend;spec.loader.exec_module(backend)
 return capture,backend

def private_directory(path):
 path=Path(path)
 if path.is_symlink() or not path.is_dir() or path.stat().st_uid!=os.geteuid() or path.stat().st_mode&0o077:raise ValueError('private_directory')
 return path

def save_exact(directory,name,body):
 directory=private_directory(directory)
 fd=os.open(directory/name,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
 with os.fdopen(fd,'wb') as stream:stream.write(body);stream.flush();os.fsync(stream.fileno())
 fd=os.open(directory,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
 try:os.fsync(fd)
 finally:os.close(fd)
 return {'file':name,'bytes':len(body),'sha256':hashlib.sha256(body).hexdigest()}

def local_dsn(dsn,database):
 parsed=urlsplit(dsn)
 if parsed.scheme not in ('postgresql','postgres') or parsed.hostname!='127.0.0.1' or parsed.port!=5432 or parsed.path!='/'+database or parsed.query or parsed.fragment:raise ValueError('synthetic_loopback_only')
 return dsn

def generate_fresh_primary(*,source_dsn,source_archive,directory,capture,output):
 """Call AFTER one fresh fixture.apply(database='postgres'), with source retained.

 Run only inside the future source's verified loopback-sharing Python sidecar.
 No alternate dump runner/connector: 12282 exports, dumps and captures through
its own original exporter and size/signal-aware runner. No old receipt reuse.
"""
 directory=private_directory(directory);source_dsn=local_dsn(source_dsn,'postgres')
 if file_sha(source_archive)!=SOURCE_ARCHIVE_SHA:raise ValueError('source_archive_binding')
 canonical=directory/'capture-observed-manifest.json'  # actual NEW fixture output
 source_observed=json.loads(canonical.read_bytes())
 if len(source_observed['business_tables'])!=119:raise ValueError('fixture_inventory')
 connection=capture._default_connector(source_dsn)
 try:
  identity,_=capture._database_identity(connection)
  if connection.execute('select count(*) from source_transactions where coalesce(is_deleted,0)=0').fetchone()!=(30685,):raise ValueError('active_count')
 finally:
  try:connection.rollback()
  finally:connection.close()
 environment={
  'COSTFLOW_AUTHORITY_CAPTURE_MODE':'dsn','COSTFLOW_AUTHORITY_DSN':source_dsn,
  'COSTFLOW_BUSINESS_RESTORE_RELEASE_VERSION':'2.4.7-rc.1',
  'COSTFLOW_AUTHORITY_DUMP':str(directory/'primary.dump'),
  'COSTFLOW_EXPECTED_PRODUCTION_DB_IDENTITY_SHA256':identity,
  'COSTFLOW_SOURCE_COMMIT':COMMIT,'COSTFLOW_SOURCE_TREE':TREE,
  'COSTFLOW_SOURCE_ARCHIVE_SHA256':SOURCE_ARCHIVE_SHA,
  'COSTFLOW_CANONICAL_SNAPSHOT_SHA256':file_sha(canonical),
  'COSTFLOW_EXPECTED_ACTIVE_SOURCE_COUNT':'30685',
  'COSTFLOW_BUSINESS_RESTORE_EXPECTED_OUT':str(directory/'expected.json'),
  'COSTFLOW_BUSINESS_RESTORE_CAPTURE_EVIDENCE_OUT':str(directory/'generation-evidence.json')}
 # Do not log this mapping: it contains only synthetic, but still private, DSN credentials.
 code=capture.main(argv=['--generate-dump','--timeout-seconds','120','--max-dump-bytes','268435456','--reserve-disk-bytes','1073741824'],environ=environment,stdout=output)
 if code:raise ValueError('generation_rejected')
 expected=json.loads((directory/'expected.json').read_bytes())
 if expected!=source_observed:raise ValueError('source_changed_before_generation_snapshot')
 evidence=json.loads((directory/'generation-evidence.json').read_bytes())
 if evidence['generation']['exporter_held_through_dump_and_oracle'] is not True or file_sha(directory/'primary.dump')!=evidence['dump']['sha256']:raise ValueError('generation_binding')
 return {'generation_exit':code,'same_exporter_dump_and_oracle':True,'complete_restore_qualification':False}

def component_exec_argv(command,container_id):
 """Explicit native tool path adapter; never rewrites inspect or admission output.

Only find's exact original inventory call needs /gnu. The original algorithm
still receives actual stdout/exit and performs its full inventory comparison.
"""
 if re.fullmatch(r'[0-9a-f]{64}',container_id) is None or list(command[:2])!=['docker','exec']:raise ValueError('target_command')
 argv=list(command);index=2
 while index<len(argv) and argv[index] in ('-i','--interactive','--user'):
  index+=2 if argv[index]=='--user' else 1
 if index>=len(argv) or argv[index]!=container_id:raise ValueError('other_container')
 tail=argv[index+1:]
 if tail and tail[0]=='createdb':
  if index!=2 or tail[:-1]!=['createdb','-U','supabase_admin','--template=template0','--owner=supabase_admin'] or tail[-1] not in ('costflow_restore_business','costflow_restore_supabase','costflow_restore_extra'):
   raise ValueError('fixed_createdb_shape')
 elif tail==['find','/recovery','-mindepth','1','-printf','%y|%P\n']:
  argv[index+1:]=[GNU_LOADER,'--library-path',GNU_LIBS,'/gnu/usr/bin/find',*tail[1:]]
 elif not tail or tail[0] not in ('psql','pg_restore','stat','sha256sum','sh'):raise ValueError('unexpected_component_command')
 return argv

def restore_original_components(*,backend,plan_path,plan_sha256,budget,container_id,runner,remaining,check,observer):
 """Caller must independently verify this run's target image/label/isolation.

Use real coverage/globals/three DB/sequence/files/config/attachment artifacts.
No deferred primary, empty stand-ins, ACL/owner filters or replacement oracle.
This is the original component helper, NOT fixed same-host main admission.
"""
 plan=backend._component_plan(plan_path,plan_sha256,budget=budget,check=check)
 if set(plan['databases'])!={'postgres','_supabase','synthetic_extra'}:raise ValueError('complete_synthetic_database_inventory')
 if {name:value['target'] for name,value in plan['databases'].items()}!={'postgres':'costflow_restore_business','_supabase':'costflow_restore_supabase','synthetic_extra':'costflow_restore_extra'}:raise ValueError('fixed_target_mapping')
 if any(not members for members in plan['archive_members'].values()):raise ValueError('empty_file_component')
 def transport(command,**kwargs):
  check();kwargs['timeout']=min(kwargs['timeout'],remaining())
  return runner(component_exec_argv(command,container_id),**kwargs)
 return backend._restore_components(plan,runner=transport,container_id=container_id,timeout=min(300,remaining()),check=check,synthetic_observer=observer)

def compare_target_manifest(*,capture,target_dsn,expected_path,directory):
 """Only in the target's verified Python sidecar: independent full RRRO capture."""
 local_dsn(target_dsn,'costflow_restore_business')
 tables,manifest=capture.restore_contract('2.4.7-rc.1')
 spec=capture.CaptureSpec(business_tables=tables,business_table_manifest=manifest,role=capture.CAPTURE_SPEC.role,table_privileges=capture.CAPTURE_SPEC.table_privileges,schema_privileges=capture.CAPTURE_SPEC.schema_privileges)
 connection=capture._default_connector(target_dsn)
 try:
  capture._begin_read_only_snapshot(connection)
  actual,counts=capture._capture_manifest(connection,spec)
  active=connection.execute('select count(*) from source_transactions where coalesce(is_deleted,0)=0').fetchone()[0]
 finally:
  try:connection.rollback()
  finally:connection.close()
 body=capture._artifact_bytes(actual);saved=save_exact(directory,'target-observed-manifest.json',body)
 expected=json.loads(Path(expected_path).read_bytes())
 if actual!=expected or active!=30685:raise ValueError('target_full_manifest_mismatch')
 return {'manifest':saved,'counts':counts,'active_sources':active,'full_manifest_equal':True,'complete_restore_qualification':False}

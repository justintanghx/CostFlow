#!/usr/bin/env python3
"""One explicit local synthetic component rehearsal. --describe never executes it."""
import argparse
import datetime as dt
import hashlib
import io
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import signal
import subprocess
import tarfile
import tempfile
import stat
import time
import uuid
import dump_restore_steps as steps
import component_materials as materials

ROOT=Path(__file__).resolve().parent
CACHE=DEPS=IDENTITY=SOURCE=BACKEND=STATE=ADMISSION=PATH_VALUES=None
PG='postgres@sha256:8b963ea3038c3b32182ee7f592ccde21242fa7c5fd9d1b72aa333c27f1bfc809'
PY='python@sha256:70729b46c69b4f1e97c4822c1af3df53a1476cf5ddc6c087c0c10bc3a5678c2f'
IMAGES={PG:'sha256:0b42deb40e1694f2595be402b1c3d9f0ab132aef0912f0904d1f3efc94edc9e1',PY:'sha256:ce3ff9524414289fc922d9d5dc1de87abc77a39ff2ff5007435839f2af1d7569'}
LABEL='costflow.synthetic.component_harness_v4'
CID=re.compile(r'[0-9a-f]{64}')
MIB=1024**2
GIB=1024**3

class Stop(RuntimeError):pass
def utc():return dt.datetime.now(dt.timezone.utc).isoformat()
def json_bytes(value):return (json.dumps(value,ensure_ascii=False,indent=2)+'\n').encode()

def write(path,body):
 fd=os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
 with os.fdopen(fd,'wb') as stream:stream.write(body);stream.flush();os.fsync(stream.fileno())
 fd=os.open(path.parent,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
 try:os.fsync(fd)
 finally:os.close(fd)

def copy_public_gnu_runtime(gnu,manifest):
 """Seal only this new public copy's modes; never chmod cache or private paths."""
 directories=set();files={}
 def new_directory(path):
  path.mkdir(mode=0o755)  # Exclusive creation; an existing path is never chmod'ed.
  fd=os.open(path,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
  try:
   os.fchmod(fd,0o755)  # mkdir's mode alone is restricted by inherited umask 077.
   if stat.S_IMODE(os.fstat(fd).st_mode)!=0o755:raise Stop('gnu_directory_mode')
  finally:os.close(fd)
  directories.add(path)
 new_directory(gnu)
 for value in manifest:
  relative=Path(value['path'].lstrip('/'))
  if not relative.parts or '..' in relative.parts:raise Stop('gnu_path')
  src=CACHE/'official-gnu-runtime'/relative;dst=gnu/relative
  if src.is_symlink() or not src.is_file() or steps.file_sha(src)!=value['sha256'] or src.stat().st_size!=value['bytes']:raise Stop('gnu_bytes')
  for parent in reversed(dst.relative_to(gnu).parents):
   directory=gnu/parent
   if not directory.exists():new_directory(directory)
   elif directory not in directories:raise Stop('gnu_copy_inventory')
  write(dst,src.read_bytes());dst.chmod(0o755);files[dst]=value
 # Check every directory and full loader/library/tool path, not just the ELF file.
 actual={gnu,*gnu.rglob('*')}
 if actual!=directories|set(files):raise Stop('gnu_copy_inventory')
 for path in actual:
  info=path.lstat()
  if stat.S_ISLNK(info.st_mode) or info.st_uid!=os.geteuid() or stat.S_IMODE(info.st_mode)!=0o755:raise Stop('gnu_copy_mode')
  if any(name in os.listxattr(path,follow_symlinks=False) for name in ('system.posix_acl_access','system.posix_acl_default')):raise Stop('gnu_copy_acl')
  if path in directories:
   if not stat.S_ISDIR(info.st_mode):raise Stop('gnu_copy_directory')
  elif not stat.S_ISREG(info.st_mode) or info.st_nlink!=1 or info.st_size!=files[path]['bytes'] or steps.file_sha(path)!=files[path]['sha256']:raise Stop('gnu_copy_bytes')
 return {'complete':True,'reader_uid':70,'evidence':'all copied paths mode0755 without extended POSIX ACL; no runtime UID probe','directories':len(directories),'files':len(files),'symlinks':0,'source_bytes_bound':True}

def ensure_target_directory(artifacts):
 target=artifacts/'target'
 if not target.exists():target.mkdir(mode=0o700)
 return steps.private_directory(target)

INSPECT='{"Id":{{json .Id}},"Image":{{json .Image}},"Run":{{json (index .Config.Labels "'+LABEL+'")}},"State":{{json .State}},"HostConfig":{{json .HostConfig}},"Mounts":{{json .Mounts}},"NetworkSettings":{{json .NetworkSettings}},"Config":{"User":{{json .Config.User}},"Entrypoint":{{json .Config.Entrypoint}},"Cmd":{{json .Config.Cmd}}}}'

def verify_inspection(item,*,cid,image,run,network,memory,pids,user,binds,tmpfs,entrypoint,command,writable=(),running=False):
 h=item['HostConfig'];cfg=item['Config'];mounts=item['Mounts']
 if item['Id']!=cid or item['Image']!=IMAGES[image] or item['Run']!=run:raise Stop('container_identity')
 if item['State']['Running'] is not running:raise Stop('running_state')
 if h['NetworkMode']!=network or h['ReadonlyRootfs'] is not True or h['Privileged'] is not False or h.get('PortBindings') or h.get('Devices') or h.get('DeviceRequests') or h.get('CapAdd') or h.get('VolumesFrom'):raise Stop('isolation')
 if any(h.get(k) not in ('','private') for k in ('PidMode','IpcMode','UTSMode','UsernsMode')) or any(v is not None for v in (item['NetworkSettings'].get('Ports') or {}).values()):raise Stop('isolation')
 if h['Memory']!=memory*MIB or h['MemorySwap']!=memory*MIB or h['NanoCpus']!=1000000000 or h['PidsLimit']!=pids or h['RestartPolicy']['Name']!='no' or h.get('Tmpfs')!=tmpfs:raise Stop('resource_binding')
 if set(h.get('CapDrop') or [])!={'ALL'} or 'no-new-privileges' not in (h.get('SecurityOpt') or []):raise Stop('capabilities')
 actual={m['Destination']:m['Source'] for m in mounts if m['Type']=='bind'}
 if actual!={str(k):str(v) for k,v in binds.items()} or any(m['RW'] is not (m['Destination'] in writable) for m in mounts if m['Type']=='bind'):raise Stop('binds')
 if len(actual)!=sum(m['Type']=='bind' for m in mounts) or any(m['Type'] not in ('bind','tmpfs') for m in mounts):raise Stop('mount_inventory')
 if any(m['Type']=='tmpfs' and m['Destination'] not in tmpfs for m in mounts):raise Stop('tmpfs_inventory')
 if cfg['User']!=user or cfg['Entrypoint']!=entrypoint or cfg['Cmd']!=command:raise Stop('startup_binding')
 if not h.get('ShmSize') or h['ShmSize']>64*MIB:raise Stop('shared_memory_budget')
 if any(h.get(k) for k in ('ExtraHosts','Links','Dns','DnsSearch','DnsOptions','GroupAdd')):raise Stop('unexpected_connectivity')

class Harness:
 def __init__(self,root):
  self.root=root;root.mkdir(mode=0o700);self.out=root/'artifacts';self.out.mkdir(mode=0o700)
  self.trace=root/'trace';self.trace.mkdir(mode=0o700);self.private=root/'private';self.private.mkdir(mode=0o700)
  self.run=uuid.uuid4().hex;self.stage='input_binding';self.deadline=time.monotonic()+1200
  self.children=[];self.events=[];self.counter=0;self.unknown_create=False;self.trace_complete=True;self.secret_files=[]
  self.json_bytes=json_bytes;self.cleaning=False;self.started=utc();self.clock=time.monotonic()
 def remaining(self):
  value=self.deadline-time.monotonic()
  if value<=0:raise Stop('hard_deadline')
  return value
 def check(self):
  self.remaining()
  total=0
  for p in self.root.rglob('*'):
   info=p.lstat()
   if stat.S_ISLNK(info.st_mode):raise Stop('scratch_symlink')
   if stat.S_ISREG(info.st_mode):total+=info.st_size
  if total>GIB:raise Stop('scratch_budget')
  if shutil.disk_usage(self.root).free<GIB:raise Stop('disk_reserve')
 def descriptor(self,path):
  p=Path(path);return {'path':str(p),'bytes':p.stat().st_size,'sha256':steps.file_sha(p)}
 def artifact(self,path,body):
  self.check();write(path,body);return self.descriptor(path)
 def local_git(self,args):
  return self.call([],local_git=args)
 def call(self,argv,timeout=30,*,created_image=None,private=False,output_limit=32*MIB,input=None,allow_nonzero=False,source_archive=False,local_git=None):
  if local_git is not None and (argv or source_archive or created_image is not None or local_git not in (['rev-parse','HEAD'],['rev-parse','HEAD^{tree}'],['status','--porcelain'])):raise Stop('git_command')
  if source_archive and (argv or created_image is not None):raise Stop('archive_command')
  if (not source_archive and local_git is None and argv[0]=='create')!=(created_image is not None):raise Stop('create_binding')
  if created_image is not None and created_image not in IMAGES:raise Stop('image_binding')
  if any(v in ('-e','--env') or any(t in v.lower() for t in ('postgresql://','postgres://','password=','token=')) for v in argv):raise Stop('unsafe_argv')
  self.check();self.counter+=1;ordinal=f'{self.counter:04d}';started=utc();clock=time.monotonic()
  safe=['git','-C',str(SOURCE),'archive','--format=tar',steps.COMMIT] if source_archive else ['docker','--host=unix:///var/run/docker.sock',*argv]
  if local_git is not None:safe=['git','-C',str(SOURCE),*local_git]
  request={'stage':self.stage,'safe_argv':safe,'utc_start':started}
  if input is not None:request['stdin']={'bytes':len(input),'sha256':hashlib.sha256(input).hexdigest(),'body_not_logged':True}
  write(self.trace/(ordinal+'.request.json'),json_bytes(request))
  if created_image is not None:self.unknown_create=True
  env=dict(os.environ)
  for key in ('DOCKER_HOST','DOCKER_CONTEXT','DOCKER_TLS','DOCKER_TLS_VERIFY','DOCKER_CERT_PATH'):env.pop(key,None)
  limit=min(timeout,self.remaining());failure=None
  with tempfile.TemporaryFile() as out,tempfile.TemporaryFile() as err,tempfile.TemporaryFile() as incoming:
   if input is not None:incoming.write(input);incoming.seek(0)
   process=subprocess.Popen(safe,stdin=incoming if input is not None else subprocess.DEVNULL,stdout=out,stderr=err,env=env,start_new_session=True)
   try:
    while process.poll() is None:
     self.check()
     if time.monotonic()-clock>limit:raise Stop('child_timeout')
     if max(os.fstat(out.fileno()).st_size,os.fstat(err.fileno()).st_size)>output_limit:raise Stop('command_output_budget')
     time.sleep(.05)
   except BaseException as error:
    failure=error
    if process.poll() is None:
     os.killpg(process.pid,signal.SIGTERM)
     try:process.wait(timeout=5)
     except subprocess.TimeoutExpired:os.killpg(process.pid,signal.SIGKILL);process.wait(timeout=2)
   out.seek(0);err.seek(0);stdout=out.read(output_limit+1);stderr=err.read(output_limit+1)
  result=subprocess.CompletedProcess(safe,process.returncode,stdout,stderr)
  # Successful IDs are registered BEFORE any result artifact write, including a log failure.
  if created_image is not None and result.returncode==0 and CID.fullmatch(stdout.decode('ascii',errors='ignore').strip()):
   self.children.append((stdout.decode().strip(),created_image));self.unknown_create=False
  event={**request,'utc_end':utc(),'elapsed_seconds':time.monotonic()-clock,'exit':result.returncode,'private_streams':private,'complete':failure is None}
  directory=self.private if private else self.trace
  try:
   for stream,body in (('stdout',stdout),('stderr',stderr)):
    path=directory/(ordinal+'.'+stream+'.raw');write(path,body);event[stream]=self.descriptor(path)
   write(self.trace/(ordinal+'.result.json'),json_bytes(event));self.events.append(event)
  except (OSError,ValueError):self.trace_complete=False;raise
  if max(len(stdout),len(stderr))>output_limit:raise Stop('command_output_budget')
  if failure is not None:raise failure
  if result.returncode and not allow_nonzero:raise Stop('command_exit_nonzero')
  if created_image is not None and self.unknown_create:raise Stop('create_output_unknown')
  return result
 def sql(self,cid,db,body,*,role,private=True):
  return self.call(['exec','-i',cid,'psql','-U',role,'-d',db,'-AtX','--quiet','--set=ON_ERROR_STOP=1','--set=VERBOSITY=verbose','--single-transaction','--file=-'],timeout=30,private=private,input=body).stdout
 def inspected(self,cid,image,network,memory,pids,user,binds,tmpfs,entrypoint,command,*,writable=(),running=False):
  self.stage='isolation_inspect';q=self.call(['inspect',cid,'--format',INSPECT]);item=json.loads(q.stdout)
  verify_inspection(item,cid=cid,image=image,run=self.run,network=network,memory=memory,pids=pids,user=user,binds=binds,tmpfs=tmpfs,entrypoint=entrypoint,command=command,writable=writable,running=running)
  return item
 def pg(self,kind,bindings):
  self.stage='create_'+kind;password=secrets.token_urlsafe(32);role='postgres' if kind=='source' else 'supabase_admin'
  pw=self.private/(kind+'-password');self.artifact(pw,(password+'\n').encode());self.secret_files.append(pw)
  envfile=self.private/(kind+'.env');self.artifact(envfile,('POSTGRES_USER='+role+'\nPOSTGRES_DB=postgres\nPOSTGRES_PASSWORD='+password+'\nPGDATA=/var/lib/postgresql/data/pgdata\n').encode());self.secret_files.append(envfile)
  tmpfs={'/var/lib/postgresql/data':'rw,nosuid,nodev,size=512m,uid=70,gid=70,mode=0700','/var/run/postgresql':'rw,nosuid,nodev,noexec,size=16m,uid=70,gid=70,mode=0700','/tmp':'rw,nosuid,nodev,noexec,size=16m','/recovery':'rw,nosuid,nodev,noexec,size=16m,mode=0700'}
  native=['docker-entrypoint.sh','postgres','-c','listen_addresses=127.0.0.1','-c','shared_buffers=32MB','-c','work_mem=4MB','-c','maintenance_work_mem=32MB','-c','max_connections=12','-c','max_wal_size=64MB','-c','min_wal_size=32MB','-c','statement_timeout=10000','-c','lock_timeout=1000']
  timed=steps.explicit_gnu_timeout(['--signal=TERM','--kill-after=5s',str(max(1,int(self.remaining())))+'s',*native])
  binds={'/gnu':self.root/'gnu-runtime',**bindings}
  argv=['create','--pull=never','--name','costflow-components-'+kind+'-'+self.run,'--hostname','costflow-synthetic-'+kind,'--label',LABEL+'='+self.run,'--network=none','--read-only','--restart=no','--memory=1024m','--memory-swap=1024m','--cpus=1','--pids-limit=256','--cap-drop=ALL','--security-opt=no-new-privileges','--log-driver=none','--user','70:70','--env-file',str(envfile),'--entrypoint',timed[0]]
  for destination,options in tmpfs.items():argv+=['--tmpfs',destination+':'+options]
  for destination,source in binds.items():argv+=['--mount',f'type=bind,src={source},dst={destination},readonly']
  argv += [PG,*timed[1:]]
  cid=self.call(argv,created_image=PG).stdout.decode().strip()
  self.inspected(cid,PG,'none',1024,256,'70:70',binds,tmpfs,[timed[0]],timed[1:])
  self.stage='start_'+kind;self.call(['start',cid]);until=time.monotonic()+30
  while True:
   ready=self.call(['exec',cid,'pg_isready','-h','127.0.0.1','-U',role,'-d','postgres'],timeout=3,allow_nonzero=True)
   if ready.returncode==0:break
   if time.monotonic()>until:raise Stop('pg_not_ready')
   time.sleep(.2)
  self.inspected(cid,PG,'none',1024,256,'70:70',binds,tmpfs,[timed[0]],timed[1:],running=True)
  return cid,pw
 def worker(self,phase,cid,pw):
  self.stage='worker_'+phase
  target=ensure_target_directory(self.out)
  binds={'/driver':ROOT,'/source':SOURCE,'/backend':BACKEND,'/deps':DEPS,'/runtime':CACHE/'official-musl-runtime','/usr/bin/pg_dump':ROOT/'pg_dump_entrypoint.py','/synthetic-password':pw,'/source-archive.tar':self.root/'source.tar','/artifacts':self.out,'/target-artifacts':target,'/etc/passwd':IDENTITY/'passwd','/etc/group':IDENTITY/'group'}
  tmpfs={'/tmp':'rw,nosuid,nodev,noexec,size=16m'}
  command=['-i','PATH=/usr/local/bin:/usr/bin:/bin','LANG=C','LC_ALL=C','PYTHONPATH=/deps:/source:/source/scripts','/usr/local/bin/python','-B','/driver/phase_worker.py',phase]
  argv=['create','--pull=never','--name','costflow-components-worker-'+phase+'-'+self.run,'--label',LABEL+'='+self.run,'--network=container:'+cid,'--read-only','--restart=no','--memory=768m','--memory-swap=768m','--cpus=1','--pids-limit=128','--cap-drop=ALL','--security-opt=no-new-privileges','--user',str(os.geteuid())+':'+str(os.getegid()),'--entrypoint','/usr/bin/env']
  for destination,source in binds.items():argv+=['--mount',f'type=bind,src={source},dst={destination}'+('' if destination=='/target-artifacts' or destination=='/artifacts' and phase!='target' else ',readonly')]
  for destination,options in tmpfs.items():argv+=['--tmpfs',destination+':'+options]
  argv += [PY,*command]
  worker=self.call(argv,created_image=PY).stdout.decode().strip()
  self.inspected(worker,PY,'container:'+cid,768,128,str(os.geteuid())+':'+str(os.getegid()),binds,tmpfs,['/usr/bin/env'],command,writable=('/target-artifacts',) if phase=='target' else ('/artifacts','/target-artifacts'))
  self.stage='worker_'+phase;result=self.call(['start','--attach',worker],timeout={'fixture':90,'generate':125,'target':125,'stage':35}[phase])
  receipt=json.loads(result.stdout)
  if receipt.get('exit')!=0 or receipt.get('complete') is not True:raise Stop('worker_rejected')
  self.remove_verified(worker,PY)
  return receipt
 def raw_cleanup(self,argv):
  env=dict(os.environ)
  for key in ('DOCKER_HOST','DOCKER_CONTEXT','DOCKER_TLS','DOCKER_TLS_VERIFY','DOCKER_CERT_PATH'):env.pop(key,None)
  result=subprocess.run(['docker','--host=unix:///var/run/docker.sock',*argv],capture_output=True,env=env,timeout=max(.1,min(10,self.remaining())))
  # A persistence failure remains a failed rehearsal even if emergency cleanup succeeds.
  self.counter+=1;prefix='fallback-'+str(self.counter).zfill(4)
  try:
   write(self.trace/(prefix+'.stdout.raw'),result.stdout);write(self.trace/(prefix+'.stderr.raw'),result.stderr)
   write(self.trace/(prefix+'.json'),json_bytes({'stage':'cleanup','safe_argv':result.args,'exit':result.returncode,'utc_end':utc()}))
  except OSError:self.trace_complete=False
  return result
 def cleanup_call(self,argv):
  try:return self.call(argv,timeout=10,allow_nonzero=True)
  except (Stop,OSError,ValueError,subprocess.SubprocessError):
   self.trace_complete=False
   try:return self.raw_cleanup(argv)
   except (Stop,OSError,subprocess.SubprocessError):return None
 def remove_verified(self,cid,image):
  q=self.cleanup_call(['inspect',cid,'--format','{{.Image}}|{{index .Config.Labels "'+LABEL+'"}}'])
  if q is None or q.returncode or q.stdout.strip()!=(IMAGES[image]+'|'+self.run).encode():raise Stop('cleanup_identity_unknown')
  q=self.cleanup_call(['rm','--force','--volumes',cid])
  if q is None or q.returncode:raise Stop('cleanup_exit_unknown')
  self.children=[p for p in self.children if p[0]!=cid]
 def cleanup(self):
  self.cleaning=True;self.deadline=time.monotonic()+60;self.stage='cleanup';out=[]
  if self.unknown_create:
   q=self.cleanup_call(['ps','-aq','--no-trunc','--filter','label='+LABEL+'='+self.run])
   if q is None or q.returncode:out.append({'discovery_complete':False})
   else:
    for raw in q.stdout.splitlines():
     cid=raw.decode('ascii',errors='ignore')
     if CID.fullmatch(cid) is None:out.append({'discovery_complete':False});continue
     check=self.cleanup_call(['inspect',cid,'--format','{{.Image}}|{{index .Config.Labels "'+LABEL+'"}}'])
     for image,identity in IMAGES.items():
      if check is not None and check.returncode==0 and check.stdout.strip()==(identity+'|'+self.run).encode() and not any(p[0]==cid for p in self.children):self.children.append((cid,image))
  for cid,image in reversed(self.children.copy()):
   try:self.remove_verified(cid,image);out.append({'identity_verified':True,'remove_exit':0})
   except (Stop,OSError,ValueError):out.append({'identity_verified_or_removal_unknown':True})
  for p in self.secret_files:
   try:p.unlink()
   except OSError:out.append({'credential_file_removal':False})
  q=self.cleanup_call(['ps','-aq','--filter','label='+LABEL+'='+self.run])
  remaining=None if q is None or q.returncode else bool(q.stdout.strip())
  staging={'complete':False,'retained':True}
  if remaining is False and not self.children:
   try:staging=materials.cleanup_target_dump_staging(self)
   except (OSError,ValueError):staging={'complete':False,'retained':True}
  return {'complete':remaining is False and not self.children and staging['complete'] is True and all(not p.exists() for p in self.secret_files) and all(v.get('remove_exit')==0 for v in out),'operations':out,'dump_staging':staging,'owned_containers_remaining':remaining,'synthetic_credentials_removed':all(not p.exists() for p in self.secret_files)}

def prepare_inputs(c):
 c.stage='input_binding'
 import restore_component_profile as profile
 profile.execution_binding(ADMISSION,ROOT.parents[1])
 binding=profile.verify_entry_bindings(ROOT.parents[1], ROOT)
 profile.verify_sources(PATH_VALUES,profile.read_json(ROOT.parents[1]/'requirements/cloud-test-runtime.json')[profile.PROFILE])
 profile.verify_runtime(PATH_VALUES,binding)
 c.check()
 binding=json.loads((ROOT/'code-manifest.json').read_text())
 if (os.geteuid(),os.getegid())!=(1000,1000):raise Stop('worker_os_identity')
 for name,digest in binding['execution_files'].items():
  if Path(name).name!=name or steps.file_sha(ROOT/name)!=digest:raise Stop('code_hash')
 if not os.access(ROOT/'pg_dump_entrypoint.py',os.X_OK):raise Stop('pg_dump_executable')
 if set(binding['execution_files'])!={'harness_controller.py','component_materials.py','dump_restore_steps.py','ddl_fixture.py','synthetic_population.py','phase_worker.py','pg_dump_entrypoint.py'}:raise Stop('code_inventory')
 for relative,expected in binding['runtime_files'].items():
  path=(IDENTITY/relative.split('/',1)[1] if relative.startswith('worker-identity/') else
        DEPS/relative.split('/',1)[1] if relative.startswith('python-dependencies/') else CACHE/relative)
  if path.is_symlink() or not path.is_file() or steps.file_sha(path)!=expected['sha256'] or path.stat().st_size!=expected['bytes']:raise Stop('runtime_file_binding')
 for name in ('runtime-bridge-final-receipt.json','composite-runtime-v2-receipt.json'):
  if json.loads((ROOT/'runtime-provenance'/name).read_text()).get('complete') is not True:raise Stop('runtime_receipt')
 _,backend=steps.load_originals()
 # Exact Git source object/working tree; no checkout, fetch, mutation or replacement.
 for args,expected in ((['rev-parse','HEAD'],steps.COMMIT),(['rev-parse','HEAD^{tree}'],steps.TREE),(['status','--porcelain'],'')):
  q=c.local_git(args)
  if q.stdout.decode().strip()!=expected or q.stderr:raise Stop('source_git_binding')
 memory={k:int(v.split()[0])*1024 for k,v in (s.split(':',1) for s in Path('/proc/meminfo').read_text().splitlines())}
 if min(memory['MemAvailable'],shutil.disk_usage(c.root).free)<4*GIB:raise Stop('resource_floor')
 c.artifact(c.out/'resource-before.json',json_bytes({'available_memory_bytes':memory['MemAvailable'],'free_disk_bytes':shutil.disk_usage(c.root).free,'floor_bytes':4*GIB}))
 for image,identity in IMAGES.items():
  q=c.call(['image','inspect',image,'--format','{{.Id}}|{{json .RepoDigests}}']);actual,digests=q.stdout.decode().strip().split('|',1)
  if actual!=identity or image not in json.loads(digests):raise Stop('cached_image_identity')
 q=c.call(['image','inspect',PG,'--format','{{json .Config.Entrypoint}}|{{json .Config.Cmd}}'])
 entry,command=map(json.loads,q.stdout.decode().strip().split('|',1))
 if entry+command!=['docker-entrypoint.sh','postgres']:raise Stop('native_pg_startup')
 # Copy only verified existing GNU bytes; new directory modes, no chmod of old cache.
 receipt=json.loads((ROOT/'runtime-provenance'/'composite-runtime-v2-receipt.json').read_text())
 modes=copy_public_gnu_runtime(c.root/'gnu-runtime',receipt['gnu_manifest'])
 c.artifact(c.out/'public-gnu-copy-modes.json',json_bytes(modes))
 # Exact source archive only. The output is a code artifact, not a made-up source hash.
 c.stage='source_archive'
 archive=c.call([],timeout=30,source_archive=True,private=True,output_limit=70*MIB)
 if archive.stderr or len(archive.stdout)!=67758080 or hashlib.sha256(archive.stdout).hexdigest()!=steps.SOURCE_ARCHIVE_SHA:raise Stop('source_archive_binding')
 c.artifact(c.root/'source.tar',archive.stdout)
 return backend

def seed_auxiliary(c,source):
 c.stage='source_auxiliary_seed'
 for name,n in (('_supabase',3),('synthetic_extra',5)):
  c.call(['exec',source,'createdb','-U','postgres','--template=template0','--owner=postgres',name])
  body=('CREATE TABLE public.aux_events(id integer PRIMARY KEY,label text NOT NULL,amount numeric(20,2),currency text NOT NULL); INSERT INTO public.aux_events SELECT g,\'synthetic\'||g,(g::numeric/4),\'USD\' FROM generate_series(1,'+str(n)+')g; CREATE SEQUENCE public.synthetic_sequence; SELECT setval(\'public.synthetic_sequence\',41,false); ALTER DATABASE '+materials.q(name)+' SET work_mem=\'4MB\'; GRANT CONNECT ON DATABASE '+materials.q(name)+' TO costflow_synthetic_readers;').encode()
  c.sql(source,name,body,role='postgres')
 c.sql(source,'postgres',b"CREATE SEQUENCE public.synthetic_sequence; SELECT setval('public.synthetic_sequence',41,false);",role='postgres')

def apply():
 c=Harness(STATE);result={'schema':'costflow.local_component_harness.v4','utc_start':c.started,'complete':False,'full_restore_qualification':False,'same_host_entry_admitted':False,'production_access':False}
 def stop_signal(_signum,_frame):raise Stop('hard_deadline_or_signal')
 previous={n:signal.signal(n,stop_signal) for n in (signal.SIGALRM,signal.SIGTERM,signal.SIGINT)};signal.setitimer(signal.ITIMER_REAL,1200)
 try:
  backend=prepare_inputs(c);source,pw=c.pg('source',{})
  result['fixture']=c.worker('fixture',source,pw);seed_auxiliary(c,source)
  result['generation']=c.worker('generate',source,pw)
  directory=c.out/'materials';directory.mkdir(mode=0o700)
  plan=materials.collect(c,backend,source,directory)
  plan=materials.validate_local_plan(backend,plan,c.check)
  staging=materials.stage_target_dumps(c,backend,plan)
  sealed=c.worker('stage',source,pw)
  materials.verify_target_staging_seal(c,staging,sealed['result'])
  target,target_pw=c.pg('target',staging['binds'])
  materials.verify_target_dump_readback(c,target,staging)
  def runner(command,**kwargs):
   argv=steps.component_exec_argv(command,target)[1:]
   q=c.call(argv,timeout=min(kwargs['timeout'],c.remaining()),input=kwargs.get('input'),private=True,allow_nonzero=True)
   return subprocess.CompletedProcess(command,q.returncode,q.stdout.decode() if kwargs.get('text') else q.stdout,q.stderr.decode() if kwargs.get('text') else q.stderr)
  def observer(event):
   if event is None:return
   # Retained backend stage/operation enums; no synthetic_stderr, messages or dynamic class names.
   safe={k:event.get(k) for k in ('stage','operation','database_ordinal','returncode','sqlstate','stderr_bytes')}
   if safe['stage'] not in {'globals','database','final_readback'} or safe['operation'] not in {'executor_before_globals','apply_globals','executor_after_globals','globals_oracle','create_database','restore_dump','apply_metadata','executor_after_metadata','sequence_replay','sequence_readback','database_oracle','executor_final','globals_oracle_final','sequence_readback_final','database_oracle_final'}:raise Stop('component_diagnostic_enum')
   if safe['database_ordinal'] is not None and (type(safe['database_ordinal']) is not int or not 1<=safe['database_ordinal']<=3):raise Stop('component_diagnostic_ordinal')
   if safe['sqlstate'] is not None and re.fullmatch('[0-9A-Z]{5}',safe['sqlstate']) is None:raise Stop('component_diagnostic_sqlstate')
   c.artifact(c.out/('component-event-'+str(len(list(c.out.glob('component-event-*')))).zfill(4)+'.json'),json_bytes(safe))
  c.stage='original_component_restore'
  result['components']=backend._restore_components(plan,runner=runner,container_id=target,timeout=min(300,c.remaining()),check=c.check,synthetic_observer=observer)
  if result['components']['databases']!=3:raise Stop('component_count')
  result['target_capture']=c.worker('target',target,target_pw)
  result['complete']=True
  result['component_harness_passed']=True
 except BaseException as error:
  result['failure_stage']=c.stage
  result['exception_class']='Interrupted' if isinstance(error,(KeyboardInterrupt,SystemExit)) else 'Timeout' if isinstance(error,subprocess.TimeoutExpired) else 'OSError' if isinstance(error,OSError) else 'BoundaryError'
  if isinstance(error,Stop) and error.args and error.args[0] in {'hard_deadline','hard_deadline_or_signal','child_timeout','command_output_budget','scratch_budget','resource_floor','source_archive_binding','worker_rejected'}:result['failure_kind']=error.args[0]
  else:result['failure_kind']='stopped_fail_closed'
 finally:
  signal.setitimer(signal.ITIMER_REAL,60)
  try:result['cleanup']=c.cleanup()
  except BaseException:result['cleanup']={'complete':False,'owned_containers_remaining':None}
  signal.setitimer(signal.ITIMER_REAL,0)
  for n,handler in previous.items():signal.signal(n,handler)
  result.update(utc_end=utc(),elapsed_seconds=time.monotonic()-c.clock,trace_persist_complete=c.trace_complete)
  result['exit']=0 if result['complete'] and c.trace_complete and result['cleanup'].get('owned_containers_remaining') is False and result['cleanup'].get('synthetic_credentials_removed') and result['cleanup'].get('complete') is True else 1
  result['migration_rollback_reapply_executed']=False;result['production_coverage_validated']=False
  try:write(c.out/'final-controller-receipt.json',json_bytes(result))
  except OSError:result.update(complete=False,exit=1,final_receipt_persist_complete=False)
 print(json.dumps({'complete':result['complete'],'exit':result['exit'],'failure_stage':result.get('failure_stage'),'elapsed_seconds':result['elapsed_seconds'],'owned_containers_remaining':result['cleanup'].get('owned_containers_remaining')}))
 return result['exit']

if __name__=='__main__':
 import sys
 sys.path.insert(0,str(ROOT.parents[1]/'scripts'))
 import restore_component_profile as profile
 parser=argparse.ArgumentParser(allow_abbrev=False)
 profile.add_arguments(parser,controller=True)
 args=parser.parse_args()
 try:
  values=profile.resolve_paths(args,ROOT.parents[1]);PATH_VALUES=values
  CACHE,DEPS,IDENTITY,SOURCE,BACKEND,STATE=[values[k] for k in ('runtime_root','deps_root','identity_root','source_root','backend_root','state_root')]
  steps.SOURCE=SOURCE;steps.BACKEND=BACKEND/'phase9_local_dump_restore.py'
  if not args.apply:
   print(json.dumps(profile.plan(args,ROOT.parents[1]),indent=2));raise SystemExit(0)
  ADMISSION=args
  code=apply()
 except (OSError,ValueError,Stop):
  print(json.dumps({'complete':False,'exit':1,'failure_stage':'profile_or_controller_admission','same_host_entry_admitted':False}));code=1
 raise SystemExit(code)

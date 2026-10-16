"""Fixed, fresh synthetic source/Flow fixture. No connection creation or job execution."""
from dataclasses import dataclass
from decimal import Decimal
import hashlib
import importlib.util
import json
import sys
from pathlib import Path

SOURCE=Path('/source')
# Importing business_api.__init__ starts the app import graph. Load the exact pure file instead.
_identity_path=SOURCE/'business_api/source_identity.py'
if hashlib.sha256(_identity_path.read_bytes()).hexdigest()!='d31e57a020b80f40f479247224f62e33bf3b5a33acb895f64e9883a0e864768e':
    raise ValueError('source_identity_bytes')
_spec=importlib.util.spec_from_file_location('restore_fixture_source_identity_12282',_identity_path)
_identity=importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_identity)
record_id_for_key=_identity.record_id_for_key

COUNTS=(('ramp',10000),('speed_lark',15000),('payment_lark',5685))
ORG='local'  # Formal policies require local; ONLY the new isolated synthetic DB is writable.
FOREIGN_ORG='synthetic_denied'
PROJECTS=('SYNTH-RESTORE-A','SYNTH-RESTORE-B')
NAMES=('Synthetic Alpha Project','Synthetic Beta Project')
REVISION=1
CURRENCY='USD'
Q=Decimal('0.25')

def canonical(value):return json.dumps(value,sort_keys=True,separators=(',',':'),ensure_ascii=False)
def digest(value):return hashlib.sha256(canonical(value).encode()).hexdigest()

@dataclass(frozen=True)
class Record:
    source_key:str
    index:int
    deleted:bool=False
    @property
    def record_key(self):return f'synthetic-30685-v1/{self.source_key}/{"deleted" if self.deleted else "active"}/{self.index:05d}'
    @property
    def record_id(self):return record_id_for_key(self.record_key)
    @property
    def batch(self):return 'synthetic-30685-v1-'+self.source_key
    @property
    def principal(self):return (8+self.index%33)//2*Q
    @property
    def fee(self):return (8+self.index%33)*Q-self.principal
    @property
    def amount(self):return self.principal+self.fee
    @property
    def components(self):return {'principal':str(self.principal),'fee':str(self.fee)}
    @property
    def desc_project(self):return ' | '.join(NAMES) if self.index%10==0 else NAMES[0]
    @property
    def raw(self):return {'fixture':'synthetic-30685-v1','currency':CURRENCY,'components':self.components,
        'component_projects':{'principal':PROJECTS[0],'fee':PROJECTS[1] if self.index%10==0 else PROJECTS[0]}}

def records():
    for source,n in COUNTS:
        for i in range(n):yield Record(source,i)
        for i in range(2):yield Record(source,i,True)

def tree(record):
    if record.deleted:return ()
    root=f'{record.record_id}-SYNTH-ROOT'
    common={'org_id':ORG,'source_key':record.source_key,'record_key':record.record_key,'record_id':record.record_id,
            'source_batch_id':record.batch,'output_revision':REVISION}
    rows=[dict(common,row_id=root,parent_row_id=None,level=0,sort_order=0,is_leaf=False,
               project_name=record.desc_project,recognized_project_id='',recognized_project_name='',
               recognized_project_state='',cost_code='',recognized_cost_code='',recognized_cost_code_state='',
               recognized_cost_code_desc='',split_amount=record.amount,is_user_modified=False,
               split_basis='synthetic principal + fee',warning_flags='[]')]
    for i,(component,amount) in enumerate((('principal',record.principal),('fee',record.fee)),1):
        project_index=1 if i==2 and record.index%10==0 else 0
        manual=record.index==0 and i==1
        rows.append(dict(common,row_id=f'{record.record_id}-SYNTH-{component}',parent_row_id=root,level=1,
            sort_order=i,is_leaf=True,project_name=NAMES[project_index],recognized_project_id=PROJECTS[project_index],
            recognized_project_name=NAMES[project_index],recognized_project_state='user' if manual else 'confirmed',
            cost_code='SYNTH-'+component.upper(),recognized_cost_code='SYNTH-'+component.upper(),
            recognized_cost_code_state='user' if manual else 'confirmed',recognized_cost_code_desc=component,
            split_amount=amount,is_user_modified=manual,split_basis='synthetic '+component,warning_flags='[]'))
    return tuple(rows)

def verify_recipe(record,rows):
    if record.deleted:
        if rows:raise ValueError('deleted_tree')
        return
    if len(rows)!=3 or len({r['row_id'] for r in rows})!=3:raise ValueError('tree_cardinality')
    roots=[r for r in rows if not r['is_leaf']];leaves=[r for r in rows if r['is_leaf']]
    if len(roots)!=1 or len(leaves)!=2:raise ValueError('tree_shape')
    for row in rows:
        if any(row[k]!=v for k,v in [('record_id',record.record_id),('record_key',record.record_key),
            ('source_key',record.source_key),('source_batch_id',record.batch),('output_revision',REVISION)]):raise ValueError('identity_or_version')
    if any(r['parent_row_id']!=roots[0]['row_id'] or r['level']!=1 for r in leaves):raise ValueError('parent')
    if {r['sort_order'] for r in leaves}!={1,2}:raise ValueError('order')
    if any(r['recognized_project_id'] not in PROJECTS or r['recognized_project_name']!=NAMES[PROJECTS.index(r['recognized_project_id'])] for r in leaves):raise ValueError('synthetic_project_binding')
    if sum((r['split_amount'] for r in leaves),Decimal(0))!=record.amount or roots[0]['split_amount']!=record.amount:raise ValueError('conservation')
    for component in ('principal','fee'):
        amount=sum((r['split_amount'] for r in leaves if r['recognized_cost_code']=='SYNTH-'+component.upper()),Decimal(0))
        if amount!=Decimal(record.components[component]):raise ValueError('component')

LEAF_COLUMNS=('org_id','source_key','record_key','record_id','row_id','parent_row_id','level','sort_order','is_leaf',
 'project_name','cost_code','recognized_project_id','recognized_project_state','recognized_project_name',
 'recognized_cost_code','recognized_cost_code_state','recognized_cost_code_desc','split_amount',
 'is_user_modified','source_batch_id','output_revision','split_basis','warning_flags')

def _copy(connection,statement,rows):
    # Every COPY statement below is a fixed real table/column list, not caller-supplied scope.
    with connection.cursor() as cur:
        with cur.copy(statement) as copy:
            for row in rows:copy.write_row(row)

def populate(connection):
    if connection.execute('select count(*) from public.source_transactions').fetchone()!=(0,):raise ValueError('nonempty_fixture')
    for project,name in zip(PROJECTS,NAMES):
        connection.execute('insert into cloud_project_master(org_id,project_id,project_name,raw_json,revision) values(%s,%s,%s,%s::jsonb,1)',
            (ORG,project,name,canonical({'project_id':project,'project_name':name})))
    rows=list(records())
    if len(rows)!=30691 or len({r.record_id for r in rows})!=30691:raise ValueError('source_identity_collision')
    for r in rows:verify_recipe(r,tree(r))
    for source,n in COUNTS:
        connection.execute('insert into source_import_batches(source_batch_id,source_key,source_kind,rows_imported,raw_json,org_id,revision) values(%s,%s,%s,%s,%s::jsonb,%s,1)',
            ('synthetic-30685-v1-'+source,source,'source_rows',n+2,canonical({'fixture':'synthetic-30685-v1','currency':CURRENCY}),ORG))
    _copy(connection,'copy public.source_transactions(org_id,source_key,record_key,source_batch_id,amount,raw_json,desc_project,payee,revision,is_deleted) from stdin',
        ((ORG,r.source_key,r.record_key,r.batch,str(r.amount),canonical(r.raw),r.desc_project,'Synthetic Vendor',REVISION,int(r.deleted)) for r in rows))
    _copy(connection,'copy public.business_flow_projection_leaf_rows('+','.join(LEAF_COLUMNS)+') from stdin',
        (tuple(node[k] for k in LEAF_COLUMNS) for r in rows for node in tree(r)))
    _copy(connection,'copy public.split_rows(org_id,record_id,record_key,row_id,parent_row_id,level,sort_order,project_name,cost_code,split_amount,is_user_modified,recognized_project_id,recognized_project_state,recognized_project_name,recognized_cost_code,recognized_cost_code_state,raw_json,revision) from stdin',
        ((ORG,n['record_id'],r.record_key,n['row_id'],n['parent_row_id'],n['level'],n['sort_order'],n['project_name'],n['cost_code'],
          n['split_amount'],int(n['is_user_modified']),n['recognized_project_id'],n['recognized_project_state'],n['recognized_project_name'],
          n['recognized_cost_code'],n['recognized_cost_code_state'],canonical({'fixture':'synthetic-30685-v1','source_batch_id':r.batch,'currency':CURRENCY}),REVISION)
          for r in rows for n in tree(r)))
    _copy(connection,'copy public.cloud_source_rows(org_id,source_key,record_key,row_hash,base_row_hash,payload_json,source_row,import_batch_id,revision,is_deleted,raw_json) from stdin',
        ((ORG,r.source_key,r.record_key,digest(r.raw),digest(r.raw),canonical({'amount':str(r.amount),'raw_json':r.raw}),r.index,r.batch,1,int(r.deleted),canonical(r.raw)) for r in rows))
    # Current outputs refer to this fixed batch/revision; no job, handler, runner or publisher is called.
    connection.execute("insert into business_flow_projection_outputs(output_revision,source_key,source_batch_id,detail_rows,rollup_rows,leaf_rows) values(1,'','',30685,6,92055)")
    connection.execute("update business_projection_revisions set revision=1 where projection_key='flow'")
    connection.execute("""insert into business_flow_projection_rows(org_id,source_key,record_key,recognized_project_id,recognized_cost_code,split_amount,source_batch_id,output_revision,raw_json)
      select org_id,source_key,record_key,'','',amount::numeric,source_batch_id,1,raw_json
      from source_transactions where coalesce(is_deleted,0)=0""")
    connection.execute("""insert into business_flow_projection_rollups(org_id,source_key,recognized_project_id,split_amount,row_count,output_revision)
      select org_id,source_key,recognized_project_id,sum(split_amount),count(*),1 from business_flow_projection_leaf_rows
      where is_leaf group by org_id,source_key,recognized_project_id""")
    # Independent real RLS sentinels; neither changes ACLs or manufactures policies.
    connection.execute("insert into business_dependency_revisions(org_id,scope_key,revision) values('local','synthetic-30685-sentinel',1),('synthetic_denied','synthetic-30685-sentinel',1)")
    return verify_database(connection)

def verify_database(connection):
    groups=connection.execute("select source_key,count(*) filter(where is_deleted=0),count(*) filter(where is_deleted<>0) from source_transactions group by source_key order by source_key").fetchall()
    if sorted(groups)!=sorted((k,n,2) for k,n in COUNTS):raise ValueError('source_count')
    counts=connection.execute('select count(*),count(*) filter(where is_leaf),count(*) filter(where is_user_modified) from business_flow_projection_leaf_rows').fetchone()
    if counts!=(92055,61370,3):raise ValueError('tree_count')
    # Complete currentbatch scope; no historical leaf is counted as current.
    bad=connection.execute("""with current_trees as (
       select s.source_key,s.record_key,s.amount::numeric as amount,s.raw_json,count(f.row_id) as nodes,
       count(*) filter(where f.is_leaf) as leaves,
       sum(f.split_amount) filter(where f.is_leaf) as leaf_amount,
       sum(f.split_amount) filter(where not f.is_leaf) as root_amount,
       sum(f.split_amount) filter(where f.is_leaf and f.recognized_cost_code='SYNTH-PRINCIPAL') as principal,
       sum(f.split_amount) filter(where f.is_leaf and f.recognized_cost_code='SYNTH-FEE') as fee
       from source_transactions s left join business_flow_projection_leaf_rows f
         on (f.org_id,f.source_key,f.record_key,f.source_batch_id)=(s.org_id,s.source_key,s.record_key,s.source_batch_id)
       where s.is_deleted=0 group by s.source_key,s.record_key,s.amount,s.raw_json)
       select count(*) from current_trees where nodes<>3 or leaves<>2 or leaf_amount is distinct from amount
       or root_amount is distinct from amount or principal is distinct from (raw_json->'components'->>'principal')::numeric
       or fee is distinct from (raw_json->'components'->>'fee')::numeric or raw_json->>'currency' is distinct from 'USD'""").fetchone()[0]
    if bad:raise ValueError('conservation')
    orphan=connection.execute("""select count(*) from business_flow_projection_leaf_rows f
      left join business_flow_projection_leaf_rows p on (p.org_id,p.source_key,p.record_key,p.row_id,p.source_batch_id)=(f.org_id,f.source_key,f.record_key,f.parent_row_id,f.source_batch_id)
      where f.is_leaf and (p.row_id is null or p.is_leaf or f.level<>1 or p.level<>0 or f.output_revision<>1 or p.output_revision<>1)""").fetchone()[0]
    drift=connection.execute("""select count(*) from business_flow_projection_leaf_rows f full join split_rows s
       on (s.org_id,s.row_id,s.record_id)=(f.org_id,f.row_id,f.record_id)
       where f.row_id is null or s.row_id is null or s.split_amount::numeric is distinct from f.split_amount
       or s.is_user_modified<>f.is_user_modified::int or s.parent_row_id is distinct from f.parent_row_id""").fetchone()[0]
    if orphan or drift:raise ValueError('split_tree_drift')
    return {'active_sources':30685,'deleted_sources':6,'tree_nodes':92055,'leaf_rows':61370,'manual_leaves':3,
            'currency':'USD','source_leaf_component_conservation':True,'currentbatch_bound':True,'stable_id_mapping':'original record_id_for_key',
            'split_row_amounts_binary_exact_quarter_units':True,'business_application_qualification':False}

def permissions(connection):
    import psycopg
    cases=[]
    # Baseline confirms the row exists before the real restricted role hides it.
    if connection.execute("select count(*) from business_dependency_revisions where org_id='synthetic_denied'").fetchone()!=(1,):raise ValueError('rls_sentinel')
    with connection.transaction(force_rollback=True):
        connection.execute('set local role costflow_business')
        if connection.execute("select count(*) from source_transactions where is_deleted=0").fetchone()!=(30685,):raise ValueError('runtime_read')
        if connection.execute("select row_security_active('public.business_dependency_revisions')").fetchone()!=(True,):raise ValueError('rls_inactive')
        if connection.execute("select count(*) from business_dependency_revisions where scope_key='synthetic-30685-sentinel'").fetchone()!=(1,):raise ValueError('rls_visibility')
        connection.execute("insert into business_dependency_revisions(org_id,scope_key) values('local','synthetic-positive-rollback')")
    cases.extend([{'case':'runtime_source_read','passed':True},{'case':'rls_local_read_and_foreign_hidden','passed':True},{'case':'rls_local_insert_rolled_back','passed':True}])
    negatives=[('rls_foreign_insert','costflow_business','business_dependency_revisions','INSERT',True,
        "insert into business_dependency_revisions(org_id,scope_key) values('synthetic_denied','synthetic-negative')"),
       ('acl_session_insert','costflow_business','cloud_sessions','INSERT',False,
        "insert into cloud_sessions(session_id,user_id) values('00000000-0000-4000-8000-000000000099','00000000-0000-4000-8000-000000000001')"),
       ('acl_anon_flow_read','anon','business_flow_projection_leaf_rows','SELECT',False,'select count(*) from business_flow_projection_leaf_rows'),
       ('acl_authenticated_flow_read','authenticated','business_flow_projection_leaf_rows','SELECT',False,'select count(*) from business_flow_projection_leaf_rows')]
    for label,role,table,privilege,has_grant,statement in negatives:
        if connection.execute('select has_table_privilege(%s,%s,%s)',(role,'public.'+table,privilege)).fetchone()!=(has_grant,):raise ValueError('acl_expectation')
        try:
            with connection.transaction(force_rollback=True):
                connection.execute('set local role '+role)  # fixed internal three-role whitelist above
                connection.execute(statement)
        except psycopg.Error as error:
            if error.sqlstate!='42501':raise
            cases.append({'case':label,'passed':True,'sqlstate':'42501','table_grant':has_grant})
        else:raise ValueError('expected_denial_missing')
    return cases

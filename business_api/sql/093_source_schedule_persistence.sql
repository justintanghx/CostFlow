-- Persist the existing ApiSourceNightlySchedule protocol. No rows, clock,
-- identity, authorization or provider access are created by this migration.
-- Only the reviewed legacy scheduler may be upgraded in place.
-- Candidate only: inclusion here does not extend any production migration profile.
-- Adopt only the deployed pre-093 schema. The three existing relations also
-- serve project_master and vendor_master. Keep their OIDs, rows and run keys.
do $upgrade$
declare
    legacy_shape text;
begin
    if to_regclass('public.business_api_source_schedule_configs') is null
       and to_regclass('public.business_api_source_schedule_heads') is null
       and to_regclass('public.business_api_source_schedule_slots') is null then
        create table public.business_api_source_schedule_configs (
          org_id text not null check(org_id='local'),
          source_id text not null check(source_id in (
            'speed_lark','payment','budget_directory','sfh_budget','sfh_contracts',
            'adu_contracts','project_master','vendor_master')),
          enabled boolean not null default false,
          publish_enabled boolean not null default false,
          time_zone text not null default 'Asia/Shanghai' check(length(time_zone) between 1 and 100),
          local_time time not null default '02:00:00',
          config_revision bigint not null default 1 check(config_revision>0),
          activated_at timestamptz not null default clock_timestamp(),
          primary key(org_id,source_id),
          check(not publish_enabled or enabled)
        );

        create table public.business_api_source_schedule_heads (
          org_id text not null,
          source_id text not null,
          primary key(org_id,source_id),
          foreign key(org_id,source_id) references public.business_api_source_schedule_configs(org_id,source_id)
        );

        create table public.business_api_source_schedule_slots (
          org_id text not null,
          source_id text not null,
          run_id uuid not null,
          slot_date date not null,
          config_revision bigint not null check(config_revision>0),
          state text not null check(state in ('ready','running','retry_wait','published','failed','cancelled')),
          generation integer not null default 0 check(generation between 0 and 3),
          claim_id uuid not null,
          lease_until timestamptz not null,
          retry_at timestamptz,
          failure_code text,
          publication_receipt jsonb,
          progress jsonb not null default '{}'::jsonb check(jsonb_typeof(progress)='object'),
          trigger_key text not null check(length(trigger_key) between 1 and 200),
          trigger_kind text not null check(trigger_kind in ('legacy','nightly','request')),
          request_hash text not null check(request_hash ~ '^[0-9a-f]{64}$'),
          requested_by text not null default '',
          actor_session_id text not null default '',
          grant_id uuid,
          created_at timestamptz not null default clock_timestamp(),
          primary key(org_id,source_id,run_id),
          unique(org_id,source_id,trigger_key),
          foreign key(org_id,source_id) references public.business_api_source_schedule_configs(org_id,source_id),
          check(publication_receipt is null or jsonb_typeof(publication_receipt)='object'),
          check(state <> 'published' or publication_receipt is not null),
          check(state <> 'retry_wait' or retry_at is not null)
        );
        return;
    end if;
    lock table public.business_api_source_schedule_configs, public.business_api_source_schedule_heads,
        public.business_api_source_schedule_slots in access exclusive mode;
    with target as (
        select c.*, n.nspname
        from pg_class c join pg_namespace n on n.oid=c.relnamespace
        where c.oid in (to_regclass('public.business_api_source_schedule_configs'),
                        to_regclass('public.business_api_source_schedule_heads'),
                        to_regclass('public.business_api_source_schedule_slots'))
    ), structures as (
        select relname, jsonb_build_array(
            relkind, relpersistence, relrowsecurity, relforcerowsecurity, relispartition,
            obj_description(t.oid,'pg_class'),
            (select jsonb_agg(jsonb_build_array(a.attname,format_type(atttypid,atttypmod),attnotnull,
                         pg_get_expr(d.adbin,d.adrelid),a.attidentity,a.attgenerated) order by attnum)
             from pg_attribute a left join pg_attrdef d on d.adrelid=a.attrelid and d.adnum=a.attnum
             where a.attrelid=t.oid and a.attnum>0 and not a.attisdropped),
            (select jsonb_agg(jsonb_build_array(conname,replace(pg_get_constraintdef(k.oid),
                          quote_ident(t.nspname)||'.',''),convalidated) order by conname)
             from pg_constraint k where k.conrelid=t.oid),
            (select jsonb_agg(jsonb_build_array(i.relname,x.indisunique,x.indisvalid,x.indisready,
                         x.indkey::text,pg_get_expr(x.indpred,x.indrelid),pg_get_expr(x.indexprs,x.indrelid))
                         order by i.relname)
             from pg_index x join pg_class i on i.oid=x.indexrelid where x.indrelid=t.oid),
            (select jsonb_agg(jsonb_build_array(polname,polcmd,polpermissive,
                        (select jsonb_agg(rolname order by rolname) from pg_roles where oid=any(polroles)),
                        pg_get_expr(polqual,polrelid),pg_get_expr(polwithcheck,polrelid)) order by polname)
             from pg_policy where polrelid=t.oid),
            exists(select from pg_trigger where tgrelid=t.oid and not tgisinternal),
            exists(select from pg_rewrite where ev_class=t.oid),
            exists(select from pg_inherits where inhparent=t.oid or inhrelid=t.oid),
            exists(select from pg_attribute where attrelid=t.oid and attacl is not null),
            (select jsonb_agg(jsonb_build_array(coalesce(r.rolname,'PUBLIC'),a.privilege_type,
                        a.is_grantable) order by coalesce(r.rolname,'PUBLIC'),a.privilege_type)
             from aclexplode(t.relacl) a left join pg_roles r on r.oid=a.grantee
             where a.grantee<>t.relowner)
        ) as properties from target t
    )
    select encode(sha256(convert_to(jsonb_object_agg(relname,properties)::text,'UTF8')),'hex')
    into legacy_shape from structures;
    if legacy_shape is distinct from '9e87f4e28927880ea81c501da089a03b83eee9b76f5d23563f72bec81a70d3dd' then
        raise exception 'unrecognized pre-093 source schedule schema';
    end if;
    if exists(select from public.business_api_source_schedule_slots
              where state in ('ready','running','retry_wait')) then
        raise exception 'source schedule has unfinished runs';
    end if;

    alter table public.business_api_source_schedule_configs
        alter column time_zone set default 'Asia/Shanghai',
        add check (source_id in ('speed_lark','payment','budget_directory','sfh_budget',
                                 'sfh_contracts','adu_contracts','project_master','vendor_master')),
        add check (length(time_zone) between 1 and 100), add check (config_revision>0),
        add check (not publish_enabled or enabled);
    alter table public.business_api_source_schedule_slots
        alter column generation type integer,
        alter column generation set default 0,
        alter column run_id drop default,
        alter column request_hash set not null,
        alter column created_at set not null,
        alter column created_at set default clock_timestamp(),
        alter column requested_by set default '',
        alter column actor_session_id set default '',
        add column progress jsonb not null default '{}'::jsonb check(jsonb_typeof(progress)='object'),
        add check(config_revision>0), add check(length(trigger_key) between 1 and 200),
        add check(request_hash ~ '^[0-9a-f]{64}$'),
        add check(publication_receipt is null or jsonb_typeof(publication_receipt)='object'),
        add check(state<>'retry_wait' or retry_at is not null),
        add foreign key(org_id,source_id) references public.business_api_source_schedule_configs(org_id,source_id),
        add unique using index business_api_source_run_trigger_unique;
    -- PostgreSQL enforces these checks on every subsequent insert/update.
    -- Preserve missing historical actor/session values on terminal runs.
    alter table public.business_api_source_schedule_slots
        add constraint schedule_requested_by_present check(requested_by is not null) not valid,
        add constraint schedule_actor_session_id_present check(actor_session_id is not null) not valid;
    drop policy api_source_schedule_configs_local on public.business_api_source_schedule_configs;
    drop policy api_source_schedule_heads_local on public.business_api_source_schedule_heads;
    drop policy api_source_schedule_slots_local on public.business_api_source_schedule_slots;
end
$upgrade$;

create index source_schedule_pending_runs on public.business_api_source_schedule_slots
  (org_id,source_id,config_revision,created_at,slot_date,run_id)
  where state in ('ready','running','retry_wait');
create index source_schedule_published_runs on public.business_api_source_schedule_slots
  (org_id,source_id,config_revision,created_at desc,slot_date desc,run_id desc)
  where state='published';

revoke all on public.business_api_source_schedule_configs,
  public.business_api_source_schedule_heads,public.business_api_source_schedule_slots
  from public,costflow_business;
revoke all on public.business_api_source_schedule_configs,
  public.business_api_source_schedule_heads,public.business_api_source_schedule_slots
  from anon,authenticated,service_role;
grant select,insert,update on public.business_api_source_schedule_configs,
  public.business_api_source_schedule_heads,public.business_api_source_schedule_slots
  to costflow_business;
alter table public.business_api_source_schedule_configs enable row level security;
alter table public.business_api_source_schedule_heads enable row level security;
alter table public.business_api_source_schedule_slots enable row level security;
create policy source_schedule_configs_local on public.business_api_source_schedule_configs
  for all to costflow_business using(org_id='local') with check(org_id='local');
create policy source_schedule_heads_local on public.business_api_source_schedule_heads
  for all to costflow_business using(org_id='local') with check(org_id='local');
create policy source_schedule_slots_local on public.business_api_source_schedule_slots
  for all to costflow_business using(org_id='local') with check(org_id='local');
comment on table public.business_api_source_schedule_configs is 'costflow.source-schedule.v1; disabled until explicit current-actor configuration';
comment on table public.business_api_source_schedule_heads is 'costflow.source-schedule.v1; existing source claim mutex';
comment on table public.business_api_source_schedule_slots is 'costflow.source-schedule.v1; existing durable run, claim, and atomic publication receipt';

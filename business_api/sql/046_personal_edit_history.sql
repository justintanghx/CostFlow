-- Personal interactive history is bounded; immutable business_mutations remain
-- the audit authority after an action falls outside the ten-edit boundary.
create table if not exists public.business_edit_history (
  org_id text not null,
  user_id text not null,
  revision bigint not null default 0,
  cursor integer not null default 0,
  actions jsonb not null default '[]'::jsonb,
  updated_at timestamptz not null default now(),
  primary key(org_id,user_id),
  check(jsonb_typeof(actions)='array'),
  check(jsonb_array_length(actions)<=10),
  check(cursor>=0 and cursor<=jsonb_array_length(actions))
);

create table if not exists public.business_edit_history_moves (
  org_id text not null,
  user_id text not null,
  idempotency_key text not null,
  request_hash text not null,
  result jsonb not null,
  created_at timestamptz not null default now(),
  primary key(org_id,user_id,idempotency_key)
);

do $history_security$
declare table_name text;
begin
  foreach table_name in array array['business_edit_history','business_edit_history_moves'] loop
    execute format('alter table public.%I enable row level security',table_name);
    execute format('revoke all on public.%I from public,anon,authenticated',table_name);
    execute format('grant select,insert,update on public.%I to costflow_business',table_name);
    execute format('drop policy if exists costflow_business_history on public.%I',table_name);
    execute format(
      'create policy costflow_business_history on public.%I for all to costflow_business using (org_id=''local'') with check (org_id=''local'')',
      table_name
    );
  end loop;
end
$history_security$;

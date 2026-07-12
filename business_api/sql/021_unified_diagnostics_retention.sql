-- Unified server diagnostics/audit event contract. Apply only in the serial environment gate.
create table if not exists public.business_diagnostics_events (
  event_id uuid primary key default gen_random_uuid(),
  diagnostics_id text not null,
  request_id text not null default '', operation_id text not null default '',
  user_id text not null default '', session_id text not null default '',
  event_type text not null, severity text not null, message text not null,
  context jsonb not null default '{}'::jsonb, created_at timestamptz not null default now()
);
create index if not exists business_diagnostics_events_correlation_idx on public.business_diagnostics_events (diagnostics_id, created_at desc);
create index if not exists business_diagnostics_events_retention_idx on public.business_diagnostics_events (created_at);
create or replace function public.prune_business_diagnostics_events(p_now timestamptz default now())
returns bigint language plpgsql security definer set search_path = public as $$
declare deleted_count bigint;
begin
  delete from business_diagnostics_events where created_at < p_now - interval '180 days';
  get diagnostics deleted_count = row_count;
  return deleted_count;
end;
$$;

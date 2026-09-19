-- A durable cache invalidator, not a business/source identity or public revision.
-- Existing proofs remain unchanged and use full validation until recomputed.
-- The volatile default initializes existing rows; rehearse this table rewrite
-- and its lock/headroom before production migration.
alter table public.source_transactions
  add column if not exists fingerprint_input_version uuid not null default gen_random_uuid();
alter table public.business_source_fingerprint_rows
  add column if not exists input_binding text;

create or replace function public.advance_source_fingerprint_input_version()
returns trigger language plpgsql as $$
begin
  new.fingerprint_input_version := gen_random_uuid();
  return new;
end;
$$;
drop trigger if exists source_fingerprint_input_version on public.source_transactions;
create trigger source_fingerprint_input_version
  before insert or update on public.source_transactions
  for each row execute function public.advance_source_fingerprint_input_version();

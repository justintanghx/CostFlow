alter table if exists business_mutations
  add column if not exists client_mutation_id text not null default '';

alter table if exists business_mutations
  add column if not exists actor_session_id text not null default '';

alter table if exists business_mutations
  add column if not exists idempotency_key text not null default '';

create unique index if not exists idx_business_mutations_idempotency_key
  on business_mutations(idempotency_key)
  where idempotency_key <> '';

alter table if exists business_mutations
  add column if not exists guard_revisions jsonb not null default '{}'::jsonb;

-- Additive Ramp complete-form identity and audit contract.
--
-- Existing rows remain readable during the migration.  The first bound
-- identity.v2 snapshot populates the new columns transactionally; subsequent
-- imports reconcile by form provenance while record identity remains global
-- to the Ramp source collection.

alter table if exists public.source_transactions
  add column if not exists source_form_key text not null default '';
alter table if exists public.source_transactions
  add column if not exists identity_version text not null default '';
alter table if exists public.source_transactions
  add column if not exists transaction_parent_hash text not null default '';
alter table if exists public.source_transactions
  add column if not exists canonical_fingerprint text not null default '';
alter table if exists public.source_transactions
  add column if not exists occurrence_ordinal bigint;
alter table if exists public.source_transactions
  add column if not exists raw_row_hash text not null default '';
alter table if exists public.source_transactions
  add column if not exists canonical_content_hash text not null default '';
alter table if exists public.source_transactions
  add column if not exists retirement_reason text not null default '';

alter table if exists public.source_import_batches
  add column if not exists source_form_key text not null default '';
alter table if exists public.source_import_batches
  add column if not exists file_sha256 text not null default '';
alter table if exists public.source_import_batches
  add column if not exists raw_multiset_hash text not null default '';
alter table if exists public.source_import_batches
  add column if not exists canonical_multiset_hash text not null default '';
alter table if exists public.source_import_batches
  add column if not exists business_changed boolean not null default true;
alter table if exists public.source_import_batches
  add column if not exists receipt_status text not null default '';

create unique index if not exists uq_source_transactions_ramp_identity_v2
  on public.source_transactions(
    source_key,
    transaction_parent_hash,
    canonical_fingerprint,
    occurrence_ordinal
  )
  where source_key = 'ramp'
    and identity_version = 'ramp.identity.v2'
    and transaction_parent_hash <> ''
    and canonical_fingerprint <> ''
    and occurrence_ordinal is not null;

create index if not exists idx_source_transactions_ramp_form_retirement
  on public.source_transactions(
    source_key,
    source_form_key,
    is_deleted,
    record_key
  )
  where source_key = 'ramp';

create index if not exists idx_source_import_batches_ramp_form_receipts
  on public.source_import_batches(
    source_key,
    source_form_key,
    imported_at desc
  )
  where source_key = 'ramp';

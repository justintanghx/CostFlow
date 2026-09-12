-- Preserve old manifest hashes; newly published source roots use an explicit format.
alter table public.business_source_snapshot_manifests
    add column hash_schema text not null default 'legacy';

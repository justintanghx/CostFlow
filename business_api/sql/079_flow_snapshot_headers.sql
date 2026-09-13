-- Small headers for cold manifest reads; definitions and business rows remain
-- in their existing stores. Digest-only patches invalidate these headers until
-- their matching presentation metadata is supplied by authoritative publication.
alter table public.business_flow_content_heads
  add column snapshot_metadata jsonb,
  add column snapshot_metadata_hash text,
  add column input_hash text,
  add constraint flow_snapshot_metadata_binding check (
    (snapshot_metadata is null and snapshot_metadata_hash is null and input_hash is null)
    or (snapshot_metadata is not null and jsonb_typeof(snapshot_metadata)='object'
      and snapshot_metadata_hash is not null and snapshot_metadata_hash ~ '^[0-9a-f]{64}$'
      and input_hash is not null and input_hash ~ '^[0-9a-f]{64}$')
  );

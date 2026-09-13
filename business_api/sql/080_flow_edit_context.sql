-- Compact context only: shared catalogs remain hash references, never copies.
alter table public.business_flow_content_heads add column edit_context jsonb
  check(edit_context is null or (jsonb_typeof(edit_context)='object'
    and coalesce(edit_context->'payload_metadata'->>'content_context_schema','')='flow_context_refs.v1'));

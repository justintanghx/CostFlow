-- Additive input only: source records and legacy flow overrides stay unchanged.
alter table public.split_rows
  add column leaf_overrides_json text not null default '{}',
  add constraint split_leaf_overrides_object check (
    jsonb_typeof(leaf_overrides_json::jsonb)='object'
  );

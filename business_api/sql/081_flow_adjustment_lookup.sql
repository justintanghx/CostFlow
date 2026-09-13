-- FLOW single-record/leaf reads use the same adjustment-history semantics as
-- complete scans. Index all three identity alternatives so an OR lookup does
-- not rescan the complete history once per requested leaf. Payloads and history
-- identities remain unchanged; these are rebuildable secondary indexes only.
create index business_adjustment_history_reference_idx
  on public.business_adjustment_history(reference_key);
create index business_adjustment_history_row_idx
  on public.business_adjustment_history((payload->>'row_id'))
  where payload->>'row_id' is not null;
create index business_adjustment_history_record_idx
  on public.business_adjustment_history((payload->>'record_id'))
  where payload->>'record_id' is not null;

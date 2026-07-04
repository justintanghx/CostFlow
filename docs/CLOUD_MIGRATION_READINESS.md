# Cloud Migration Readiness

This window does not execute the final cloud cutover. It prepares the data and
architecture so the later cloud window can migrate with less guesswork and less
risk.

## What is already locked

- `project_id` / `vendor_id` are hidden technical UIDs.
- `project_number` / `vendor_number` are display-only fields.
- Project and vendor names are business identity.
- Display-number edits must not trigger re-recognition, re-key ownership,
  history migration or split rebuild.

## Readiness Report

Generated reports come from:

- service: `costflow/services/cloud_migration_readiness.py`
- script: `scripts/cloud_migration_readiness.py`
- outputs: `data/diagnostics/cloud_migration_readiness_<timestamp>.json`
  and `.md`

Each table report records:

- row count
- primary key and logical key
- duplicate-key group count
- orphan-reference count
- tombstone count
- pending sync count
- unresolved conflict count
- content-hash availability
- recommended future cloud target
- whether RLS / OCC / audit are required
- blocker level

For `cell_state`, orphan detection follows the current runtime identity rule:
`record_id` is the stable hash of `flow_transactions.record_key`, so readiness
checks compare against active source `record_key` values instead of a nonexistent
`flow_transactions.record_id` column.

## Classification Meanings

| Classification | Meaning |
| --- | --- |
| `cloud_authoritative_now` | Already modeled as cloud-owned business data. |
| `future_cloud_authoritative` | Will become cloud-owned at full cutover, but current desktop path still stages or caches it locally. |
| `local_cache_rebuildable` | Rebuildable from authoritative data; should not be migrated as user truth. |
| `local_runtime_private` | Per-machine or runtime-local state; curate before migrating. |
| `migration_required_user_data` | User-authored state that must be preserved exactly. |
| `do_not_migrate` | Useful locally, but not part of durable cloud business truth. |

## Data That Must Be Preserved Exactly

These are the highest-risk user-data surfaces before full cloud cutover:

- `cell_state` user edits and manual recognition overrides
- manual `split_rows`
- `cloud_project_mapping` / `cloud_vendor_mapping`
- `cloud_project_profile`
- `cloud_project_cost_overrides`
- `cloud_project_budget_versions`, `cloud_project_budget_tabs`, `cloud_budget_rows`
- `cloud_contract_ledger`, `cloud_contract_ledger_lines`
- `cloud_off_process_cost`
- `cloud_report_versions`, `cloud_report_snapshots`, `cloud_report_revision_versions`
- `audit_log`
- `conflict_log`
- `cloud_rescue_requests`
- pending or dead `sync_queue` rows

## Data That Should Not Be Treated As Durable Authority

- `presenter_cache`
- `split_cache_meta`
- rebuildable auto-generated `split_rows`
- `downloads_index`
- local browser/session state
- temporary export files
- `translation_cache`
- `ocr_text_cache`
- `cost_code_embeddings`

## Future Cloud Source Model

The later full-cloud window should converge source data around these logical
targets:

- `source_artifacts`
- `source_import_batches`
- `source_transactions`
- `source_row_fingerprints`
- `source_attachment_refs`

Each future `source_transactions` row should preserve at least:

- `org_id`
- `source_key`
- `record_key`
- `source_row`
- `source_record_id`
- `request_no`
- normalized business fields
- original `raw_json`
- `source_artifact_id`
- `import_batch_id`
- `recognized_project_uid`
- `recognized_project_name_snapshot`
- `recognized_vendor_uid`
- `recognized_vendor_name_snapshot`
- `content_hash`
- `revision`
- `is_deleted`

## Source Identity Rule

The future cloud source model may preserve raw source numbers exactly as text,
but raw project or vendor numbers must never become automatic business
identity. Recognition may come from:

- names
- addresses
- door numbers
- explicit user mapping
- explicit user selection

UIDs remain technical ownership keys. Numbers remain display fields.

## How to run the report

```bash
python scripts/cloud_migration_readiness.py
python scripts/cloud_migration_readiness.py --db path\\to\\costflow.db
```

The report is read-only. It does not upload anything and does not mutate
business tables.
